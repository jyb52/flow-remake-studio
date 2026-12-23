#!/usr/bin/env python3
"""hualun-flow — AI训练师花伦. Browser UI only; no exported credentials. (Cross-platform Windows/macOS/Linux patch)"""
import argparse, contextlib, hashlib, json, os, re, shlex, shutil, sqlite3, subprocess, sys, time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass
try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt
ROOT=Path(__file__).resolve().parent
STATE=Path(os.environ.get('HUALUN_FLOW_STATE') or ROOT/'state').expanduser() # 队列和锁的位置，可用环境变量改
BRIDGE=ROOT/'ego-bridge.mjs'
# 默认浏览器是 Ego（ego-browser）。按项目分 TaskSpace，名字用环境变量 HUALUN_FLOW_SPACE 传，默认 hualun-flow。
# 自带浏览器控制的 Agent 可设 HUALUN_FLOW_BROWSER_CMD 接入自己的浏览器（实验性，协议见 docs/browser-adapter.md）。
SPACE=os.environ.get('HUALUN_FLOW_SPACE','hualun-flow')
EGO=shutil.which('ego-browser') or str(Path.home()/'.local/bin/ego-browser')
BROWSER_CMD=os.environ.get('HUALUN_FLOW_BROWSER_CMD','').strip()
TAB_RE=r'p\d+'
ACTIVE=('submitting','submitted','running','uncertain','generated')
MAX_CARDS=100
class Stop(Exception): pass

def digest(x): return hashlib.sha256(json.dumps(x,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def emit(x): print(json.dumps(x,ensure_ascii=False,indent=2),flush=True)
@contextlib.contextmanager
def db():
    STATE.mkdir(mode=0o700,exist_ok=True)
    c=sqlite3.connect(STATE/'jobs.sqlite3',timeout=15)
    c.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, created REAL, status TEXT, data TEXT)')
    try:
        with c: yield c
    finally: c.close()

def put(j):
    with db() as c: c.execute('INSERT OR REPLACE INTO jobs VALUES (?,?,?,?)',(j['id'],j['created'],j['status'],json.dumps(j,ensure_ascii=False)))
def get(i):
    with db() as c: r=c.execute('SELECT data FROM jobs WHERE id=?',(i,)).fetchone()
    if not r: raise Stop('未知任务')
    return json.loads(r[0])
def alljobs():
    with db() as c: return [json.loads(r[0]) for r in c.execute('SELECT data FROM jobs ORDER BY created')]
@contextlib.contextmanager
def lock():
    STATE.mkdir(mode=0o700,exist_ok=True)
    with open(STATE/'browser.lock','a+',encoding='utf-8') as f:
        if fcntl is not None:
            try: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise Stop('浏览器执行器忙；任务留在队列，稍后 work，不要直接操作页面')
            yield
        else:
            f.seek(0)
            if f.read(1) == '':
                f.write('0')
                f.flush()
            f.seek(0)
            try: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError: raise Stop('浏览器执行器忙；任务留在队列，稍后 work，不要直接操作页面')
            try: yield
            finally:
                f.seek(0)
                try: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError: pass

def call(cmd,tab=None,**kw):
    kw.pop('real',None)
    args={'cmd':cmd,'space':SPACE,**({'tab':tab} if tab is not None else {}),**kw}
    if BROWSER_CMD: # 自定义浏览器适配：stdin 收一行 JSON 参数，最后输出一行 HFRESULT
        argv=shlex.split(BROWSER_CMD, posix=(os.name != 'nt'))
        argv=[tok.strip('"') for tok in argv]
        stdin=json.dumps(args,ensure_ascii=False)
    else:
        if not Path(EGO).is_file(): raise Stop('找不到 ego-browser；先安装 Ego（见 README），或设置 HUALUN_FLOW_BROWSER_CMD 接入自己的浏览器')
        argv,stdin=[EGO,'nodejs'],BRIDGE.read_text(encoding='utf-8').replace('__ARGS__',json.dumps(args,ensure_ascii=False),1)
    # 1080p 高清重塑这类长等待会传 timeout（毫秒），进程多等 60 秒；其余 170 秒
    try: r=subprocess.run(argv,input=stdin,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=max(170,kw.get('timeout',0)/1000+60))
    except subprocess.TimeoutExpired: raise Stop('浏览器调用超时；提交操作的结果必须先核对')
    text=(r.stdout or '')+'\n'+(r.stderr or '') # ego-browser 把脚本的 console 输出写在 stderr
    if '[ego-browser:notice]' in text: print('Ego 有新版本可升级：ego-browser upgrade',file=sys.stderr)
    lines=[l for l in text.splitlines() if l.startswith('HFRESULT ')]
    if r.returncode or len(lines)!=1:
        raise Stop('浏览器工具失败：'+re.sub(r'https?://\S+','[URL]',((r.stderr or r.stdout) or '').strip())[-400:])
    result=json.loads(lines[0][9:])
    if not result.get('ok'): raise Stop('浏览器工具失败：'+result.get('error',''))
    return result['out']

def query(tab,selector,extract=None):
    s=call('query',tab,selector=selector,**({'extract':extract} if extract else {}))
    # Bridge may prepend a navigation receipt; only accept one complete JSON array.
    candidates=[]
    for match in re.finditer(r'(?m)^\[(?:\s|\])',s):
        try:
            value=json.loads(s[match.start():])
            if isinstance(value,list): candidates.append(value)
        except ValueError: pass
    if len(candidates)!=1: raise Stop('浏览器返回结构变化，停止解析，不猜测页面状态')
    return candidates[0]

def snapshot(tab):
    s=call('snapshot',tab)
    if re.search(r'验证码|登录已过期|Sign in to continue|验证您是真人',s) or urlsplit(current_url(s)).hostname=='accounts.google.com':
        call('handoff')
        raise Stop('需要本人登录/验证：已把 Ego 里的 '+SPACE+' 空间交给本人；本人在 Ego 里处理好后再运行同一条命令')
    return s

def has(tab,name,role='button'):
    return int(call('count',tab,find={'role':role,'name':name}))>0

def click(tab,name,role='button',selector=None):
    return call('click',tab,**({'selector':selector} if selector else {'find':{'role':role,'name':name}}))
def tabcheck(tab,project=None):
    s=snapshot(tab)
    m=re.match(r'https://flow\.google\.com/project/[a-zA-Z0-9-]+',current_url(s))
    if not m: raise Stop('目标不是已登录的 Flow 项目页')
    if project and m[0]!=project: raise Stop('项目已改变，停止以免操作错页面')
    account=re.search(r'^# account: (Google 账号.+)$',s,re.M)
    if not account: raise Stop('无法核对账号身份')
    call('hook',tab) # 页面里还没装网络记录时注册并刷新一次（Ego 不在后台记网络）
    return m[0],digest(account[1].strip())

def close_settings(tab):
    snap=snapshot(tab)
    if '生成将消耗' not in snap: return
    call('key',tab,key='Escape',real=True)
    end=time.monotonic()+5
    while time.monotonic()<end:
        if '生成将消耗' not in snapshot(tab): return
        time.sleep(0.2)
    raise Stop('设置浮层未关闭；未提交生成')

def media_ref(url):
    u=urlsplit(url or '')
    match=re.fullmatch(r'/(?:ai-sandbox-videofx/)?image/([0-9a-f-]{36})',u.path)
    if match and u.scheme=='https' and u.hostname in ('flow-content.google','storage.googleapis.com'):
        return match[1]
    if u.scheme=='https' and u.hostname=='flow.google.com' and u.path.startswith('/asb/'):
        return hashlib.sha256(url.encode()).hexdigest()
    raise Stop('素材缩略图来源无法核对；未提交')

def displayed_video_settings(snap):
    matches=re.findall(r'视频\s*·\s*(360|720)p\s*·\s*(\d+)\s*秒',snap)
    return matches[0] if len(set(matches))==1 and matches else None

def quote(tab):
    project,account=tabcheck(tab)
    if '生成将消耗' not in snapshot(tab):
        click(tab,'设置触发器')
    rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
    selected=[r['text'] for r in rows if r['checked']=='true']
    model=query(tab,'button[aria-label="选择模型系列"]')
    snap=snapshot(tab)
    if page_errors(tab): raise Stop('页面标记素材无效或模型不兼容；未提交')
    costs=re.findall(r'生成将消耗\s*([\d,]+)\s*个点数',snap)
    if model:
        model_name=model[0].replace('arrow_drop_down','').strip()
    elif 'videocam 视频' in selected and ('时长随素材而定' in snap or query(tab,'flow-video-ingredient-chip')):
        # 2026-12 Flow: 挂载视频素材后自动锁定视频编辑模型并隐藏模型下拉与时长滑杆
        model_name='video-ingredient-locked'
    else:
        model_name=''
    if len(set(costs))!=1 or not model_name or not selected: raise Stop('无法唯一核实模型/费用/参数；未提交')
    q={'project':project,'account':account,'model':model_name,'selected':selected,'credits':int(costs[0].replace(',',''))}
    abtn=query(tab,'button[aria-label^="宽高比："]',{'label':'@aria-label'})
    if len(abtn)==1 and abtn[0].get('label'):
        q['aspect_label']=abtn[0]['label'].strip()
    if 'videocam 视频' in selected:
        display=displayed_video_settings(snap)
        if not any(s in selected for s in ('360p info','720p')):
            if not display: raise Stop('当前视频模式没有可核对的原生分辨率；未提交')
            q['display_resolution']=display[0]
        if not any(re.fullmatch(r'\d+ 秒',s) for s in selected) and display:
            q['display_duration']=int(display[1])
    if 'crop_free 帧' in selected:
        slots=query(tab,'flow-ingredient-bar button',{'label':'@aria-label','image':'img@src'})
        if len(slots)!=3 or slots[0].get('label')!='图片素材' or not slots[0].get('image'):
            raise Stop('帧模式缺少起始图，未提交')
        if slots[1].get('label')!='交换第一帧和最后一帧': raise Stop('帧槽位结构改变；未提交')
        if slots[2].get('image') and slots[2].get('label')!='图片素材': raise Stop('结束帧不是图片；未提交')
        q['frames']=[media_ref(slots[0]['image']),media_ref(slots[2]['image']) if slots[2].get('image') else None]
    elif 'chrome_extension 素材' in selected or 'image 图片' in selected:
        # 图片模式也能放参考图（2026-11-10 补），参考图同样记进 ingredients 并进指纹
        chips=query(tab,'flow-ingredient-bar flow-ingredient-chip',{'image':'img@src','video':'flow-video-ingredient-chip img@src','image_chip':'flow-image-ingredient-chip img@src'})
        if len(chips)>4: raise Stop('当前素材超过已核对的 4 个槽位；未提交')
        ingredients=[]
        for chip in chips:
            kind='video' if chip.get('video') else 'image' if chip.get('image_chip') else None
            if not kind or not chip.get('image'): raise Stop('素材类型或缩略图无法核对；未提交')
            ingredients.append({'kind':kind,'ref':media_ref(chip['image'])})
        q['ingredients']=ingredients
    q['fingerprint']=digest(q)
    return q

def restore_approved(tab, approved):
    current=quote(tab)
    for field in ('project','account','model'):
        if current[field]!=approved[field]: raise Stop('账号、项目或模型改变，未提交')
    for name in approved['selected']:
        rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
        matching=[r for r in rows if r['text']==name]
        if len(matching)!=1: raise Stop('已批准参数在当前页面不可唯一定位，未提交')
        if matching[0]['checked']!='true': click(tab,name,role='radio')
    if approved.get('aspect_label') and current.get('aspect_label')!=approved['aspect_label']:
        want_aspect=approved['aspect_label'].replace('宽高比：','').strip()
        click(tab,None,selector='button[aria-label^="宽高比："]')
        choices=query(tab,'[role=menuitem],[role=menuitemradio]')
        matches=[x for x in choices if x.strip().startswith(want_aspect+' ') or x.strip()==want_aspect]
        if len(matches)!=1: raise Stop('已批准宽高比在当前菜单不可唯一定位，未提交')
        click(tab,matches[0],role='menuitem')
    current=quote(tab)
    if current['fingerprint']!=approved['fingerprint']: raise Stop('恢复参数后费用或配置不符，未提交')
    return current

def set_duration(tab, seconds):
    current=quote(tab)
    if current['model']!='Omni 1.1 Flash': raise Stop('时长设置只在已验证的 Omni 1.1 Flash 页面实现；请手动选模型并重新报价')
    name=f'{seconds} 秒'
    rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
    matches=[r for r in rows if r['text']==name]
    if len(matches)!=1: raise Stop('页面不提供唯一的 '+name+' 选项，未更改')
    if matches[0]['checked']!='true': click(tab,name,role='radio')
    updated=quote(tab)
    if name not in updated['selected']: raise Stop('时长设置未生效，未提交')
    return updated

def configure(tab,kind=None,mode=None,model=None,aspect=None,resolution=None,duration=None,count=None):
    tabcheck(tab)
    close_picker(tab)
    if '生成将消耗' not in snapshot(tab): click(tab,'设置触发器')
    def choose_radio(name):
        rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
        matches=[r for r in rows if r['text']==name]
        if len(matches)!=1: raise Stop('当前模型/模式不提供 '+name+'；未提交')
        if matches[0]['checked']!='true': click(tab,name,role='radio')
        rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
        if not any(r['text']==name and r['checked']=='true' for r in rows): raise Stop(name+' 选择未生效；未提交')
    if kind: choose_radio('image 图片' if kind=='image' else 'videocam 视频')
    if mode:
        if kind=='image' or not any(r['text']=='videocam 视频' and r['checked']=='true' for r in query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})):
            raise Stop('帧/素材模式只适用于视频')
        choose_radio('crop_free 帧' if mode=='frames' else 'chrome_extension 素材')
    if model:
        current=query(tab,'button[aria-label="选择模型系列"]')
        if len(current)!=1: raise Stop('模型控件无法唯一定位')
        if model not in current[0]:
            click(tab,'选择模型系列')
            choices=query(tab,'[role=menuitem]')
            # 菜单项可能带「将于 12月5日停用」之类的后缀（2026-11-10 起）
            matches=[x for x in choices if x.strip().endswith(model) or x.strip().startswith(model+' ')]
            if len(matches)!=1: raise Stop('当前页面没有唯一模型 '+model)
            click(tab,matches[0],role='menuitem')
            current=query(tab,'button[aria-label="选择模型系列"]')
            if len(current)!=1 or model not in current[0]: raise Stop('模型选择未生效；未提交')
    if aspect:
        prefixes={'16:9':'crop_16_9','9:16':'crop_9_16','4:3':'crop_landscape','1:1':'crop_square','3:4':'crop_portrait'}
        aspect_radio=(prefixes[aspect]+' '+aspect) if aspect in prefixes else aspect
        rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
        if any(r['text']==aspect_radio for r in rows):
            choose_radio(aspect_radio)
        else:
            abtn=query(tab,'button[aria-label^="宽高比："]',{'label':'@aria-label'})
            if len(abtn)!=1: raise Stop('当前模型/模式不提供 '+aspect_radio+'；未提交')
            if (abtn[0].get('label') or '').strip()!='宽高比：'+aspect:
                click(tab,None,selector='button[aria-label^="宽高比："]')
                choices=query(tab,'[role=menuitem],[role=menuitemradio]')
                matches=[x for x in choices if x.strip().startswith(aspect+' ') or x.strip()==aspect]
                if len(matches)!=1: raise Stop('宽高比菜单里没有唯一选项 '+aspect+'；未提交')
                click(tab,matches[0],role='menuitem')
                abtn2=query(tab,'button[aria-label^="宽高比："]',{'label':'@aria-label'})
                if len(abtn2)!=1 or (abtn2[0].get('label') or '').strip()!='宽高比：'+aspect:
                    raise Stop('宽高比选择未生效；未提交')
    if resolution: choose_radio('360p info' if resolution=='360' else '720p')
    if duration:
        rows=query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'})
        if any(r['text']==str(duration)+' 秒' for r in rows): choose_radio(str(duration)+' 秒')
        elif int(call('count',tab,find={'role':'slider','name':'时长'}) or 0)==1 or query(tab,'input[type=range][aria-label="时长"]'):
            # Omni 1.2 起时长是滑杆（2026-11-10 Ego 下核对）
            if call('slider',tab,seconds=duration)!=str(duration): raise Stop('页面时长滑杆调不到 '+str(duration)+' 秒；未提交')
        else: raise Stop('当前模型/模式不提供 '+str(duration)+' 秒；未提交')
    if count: choose_radio('x'+str(count))
    return quote(tab)

def close_picker(tab):
    # 上一步留着没关的素材选择器会挡住设置按钮
    if query(tab,'[role=option]'): call('key',tab,key='Escape')

def attach_existing(tab,slot,asset):
    if not re.fullmatch(r'[0-9a-f-]{36}',asset): raise Stop('素材资产编号无效')
    project,account=tabcheck(tab)
    close_picker(tab)
    if '生成将消耗' not in snapshot(tab): click(tab,'设置触发器')
    mode=[r['text'] for r in query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'}) if r['checked']=='true']
    if slot=='ingredient' and 'chrome_extension 素材' not in mode and 'image 图片' not in mode: raise Stop('当前不是素材模式（图片模式也可放参考图）')
    if slot in ('start','end') and 'crop_free 帧' not in mode: raise Stop('当前不是帧模式')
    if '生成将消耗' in snapshot(tab): close_settings(tab)
    if slot in ('start','end'):
        controls=query(tab,'flow-ingredient-bar button',{'label':'@aria-label','image':'img@src','text':'.'})
        target=0 if slot=='start' else 2
        if len(controls)!=3: raise Stop('当前不是帧模式或帧槽位结构改变')
        if controls[target].get('image'):
            if media_ref(controls[target]['image'])==asset: return quote(tab)
            raise Stop('目标帧槽已有其他素材；请先人工清除，未覆盖')
        trigger='开始' if slot=='start' else '结束'
        click(tab,trigger)
    else:
        click(tab,'在提示框中添加素材')
    options=query(tab,'[role=option]',{'name':'.asset-title','kind':'.type-subtitle','src':'img@src'})
    direct=[]
    for r in options:
        try: ref=media_ref(r.get('src'))
        except Stop: continue
        if ref==asset: direct.append(r)
    if len(direct)==1:
        selected=direct[0]
    else:
        # 2026-11-10 起选择器缩略图都是 /asb/ 地址、不带资产编号：按项目元数据查这个编号的标题，再按标题选唯一一项；选完由报价里的编号核对
        recs=[r for r in project_records(tab) if r['asset']==asset]
        if len(recs)!=1: raise Stop('素材编号不在当前项目里；未添加')
        named=[r for r in options if r.get('name')==recs[0]['title'] and r.get('kind') in ('图片','视频')]
        if len(named)!=1: raise Stop('素材选择器里同名素材缺失或重复；未添加')
        selected=named[0]
    if slot in ('start','end') and selected.get('kind')!='图片': raise Stop('帧槽只接受图片')
    if slot=='ingredient' and selected.get('kind') not in ('图片','视频'): raise Stop('素材类型无法核对')
    name=selected['name']+(' '+selected['kind'] if slot=='ingredient' else '')
    if slot=='ingredient' and selected.get('kind')=='图片' and len([r for r in options if r.get('name')==selected['name'] and r.get('kind')=='图片'])>1:
        selector='button[role=option]:has(img[src*="/image/'+asset+'"] )'
        if len(query(tab,selector))!=1: raise Stop('重名图片无法按资产编号定位')
        call('click',tab,real=True,selector=selector)
    else: click(tab,name,role='option')
    if has(tab,'添加到提示'): click(tab,'添加到提示')
    q=quote(tab)
    bound=q.get('frames',[]) if slot in ('start','end') else [x['ref'] for x in q.get('ingredients',[])]
    if slot in ('start','end'):
        if len(bound)!=2 or bound[0 if slot=='start' else 1]!=asset: raise Stop('帧选择未绑定到指定资产；未提交')
    elif asset not in bound: raise Stop('素材选择未绑定到指定资产；未提交')
    if q['project']!=project or q['account']!=account: raise Stop('附加素材时项目或账号改变')
    return q

def attach_file(tab,slot,path,own_media=False):
    p=Path(path).expanduser().resolve()
    if not p.is_file(): raise Stop('要上传的文件不存在')
    extension=p.suffix.lower()
    if slot in ('start','end') and extension not in ('.png','.jpg','.jpeg','.webp','.gif','.heif','.heic'):
        raise Stop('帧槽只接受页面支持的图片格式')
    if slot=='ingredient' and extension not in ('.png','.jpg','.jpeg','.webp','.gif','.heif','.heic','.mp4','.mov'):
        raise Stop('素材文件格式不在当前已核对范围')
    project,account=tabcheck(tab)
    if '生成将消耗' not in snapshot(tab): click(tab,'设置触发器')
    mode=[r['text'] for r in query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'}) if r['checked']=='true']
    if slot=='ingredient' and 'chrome_extension 素材' not in mode and 'image 图片' not in mode: raise Stop('当前不是素材模式（图片模式也可放参考图）')
    if slot in ('start','end') and 'crop_free 帧' not in mode: raise Stop('当前不是帧模式')
    close_settings(tab)
    if slot in ('start','end'):
        controls=query(tab,'flow-ingredient-bar button',{'image':'img@src'})
        target=0 if slot=='start' else 2
        if len(controls)!=3 or controls[target].get('image'): raise Stop('目标帧槽不是唯一空槽；未上传')
        click(tab,'开始' if slot=='start' else '结束')
    else: click(tab,'在提示框中添加素材')
    resource_name=p.stem if extension in ('.mp4','.mov') else p.name
    before=query(tab,'[role=option]',{'name':'.asset-title','kind':'.type-subtitle'})
    if any(r.get('name')==resource_name for r in before): raise Stop('资源列表已有同名文件；请改文件名后重试，避免选错')
    upload_media(tab,p)
    end=time.monotonic()+120
    while time.monotonic()<end:
        s=snapshot(tab)
        if re.search(r'拥有.*使用权|必要的使用权|必要权利|肖像权|确认.*权利|我同意，不再显示',s):
            if own_media:
                # 加 --own-media 表示素材是使用者本人拍的视频/本人照片：Flow 的「此视频的使用权」直接点「我同意」（不点「不再显示」，别人的素材下次仍会拦住）
                click(tab,'我同意'); time.sleep(1); continue
            call('handoff')
            raise Stop('Flow 要求本人确认上传权利：已把 Ego 里的 '+SPACE+' 空间交给本人；本人在 Ego 里确认后再运行 select-uploaded，不重复上传，不代为勾选')
        options=query(tab,'[role=option]',{'name':'.asset-title','kind':'.type-subtitle','thumb':'img@src'})
        matches=[r for r in options if r.get('name')==resource_name]
        # 旧版列表项内带 img 缩略图；新版 Flow (2026-12) 列表项仅含图标与类型文字（帧模式无类型副标题），上传完成后无 progressbar 即就绪
        kind_ready=(slot in ('start','end')) or (matches[0].get('kind') in ('图片','视频')) if len(matches)==1 else False
        if len(matches)==1 and (matches[0].get('thumb') or (kind_ready and not query(tab,'[role=progressbar]'))):
            if not matches[0].get('thumb'):
                time.sleep(1.0)
            break
        if len(matches)>1: raise Stop('上传后出现重名资源；未选择')
        time.sleep(1)
    else: raise Stop('上传后未出现唯一资源；请检查原上传任务，不重复上传')
    return {'status':'uploaded','slot':slot,'file':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
            'resource_name':resource_name,'next':'select-uploaded --tab '+str(tab)+' --slot '+slot+' --filename '+resource_name}

def clear_frame(tab,slot):
    # 帧槽里的图点一下就移除（悬停显示 cancel，2026-11-10 Ego 下实测）；上一次留下的首/尾帧要先清掉，免得混进这次
    tabcheck(tab)
    if query(tab,'[role=option]'): call('key',tab,key='Escape')
    close_settings(tab)
    controls=query(tab,'flow-ingredient-bar button',{'image':'img@src'})
    if len(controls)!=3: raise Stop('当前不是帧模式或帧槽位结构改变')
    target=0 if slot=='start' else 2
    if not controls[target].get('image'): return {'status':'empty','slot':slot}
    n=1 if slot=='start' else 2
    call('click',tab,selector=f'flow-ingredient-bar .frame-trigger:nth-child({n} of .frame-trigger) button.chip-container')
    controls=query(tab,'flow-ingredient-bar button',{'image':'img@src'})
    if len(controls)!=3 or controls[target].get('image'): raise Stop('帧槽没清空；未继续')
    return {'status':'cleared','slot':slot}

def clear_ingredients(tab):
    tabcheck(tab)
    close_picker(tab)
    close_settings(tab)
    removed=0
    for _ in range(12):
        chips=query(tab,'flow-ingredient-bar flow-ingredient-chip button')
        if not chips: break
        call('click',tab,selector='flow-ingredient-bar flow-ingredient-chip button',nth=0)
        removed+=1
        time.sleep(0.3)
    left=query(tab,'flow-ingredient-bar flow-ingredient-chip')
    if left: raise Stop('素材槽未能全部清空；未继续')
    return {'status':'cleared','removed':removed}

def select_uploaded(tab,slot,filename):
    if not filename or '/' in filename or '\\' in filename: raise Stop('只能用文件名选已上传素材')
    project,account=tabcheck(tab)
    picker_open=bool(query(tab,'[role=option]'))
    if not picker_open:
        if '生成将消耗' not in snapshot(tab): click(tab,'设置触发器')
        mode=[r['text'] for r in query(tab,'[role=radio]',{'text':'.','checked':'@aria-checked'}) if r['checked']=='true']
        if slot=='ingredient' and 'chrome_extension 素材' not in mode and 'image 图片' not in mode: raise Stop('当前不是素材模式（图片模式也可放参考图）')
        if slot in ('start','end') and 'crop_free 帧' not in mode: raise Stop('当前不是帧模式')
        close_settings(tab)
    prior_ingredients=len(query(tab,'flow-ingredient-bar flow-ingredient-chip')) if slot=='ingredient' else 0
    if not picker_open:
        if slot in ('start','end'):
            controls=query(tab,'flow-ingredient-bar button',{'image':'img@src'})
            target=0 if slot=='start' else 2
            if len(controls)!=3 or controls[target].get('image'): raise Stop('目标帧槽不是唯一空槽')
            click(tab,'开始' if slot=='start' else '结束')
        else: click(tab,'在提示框中添加素材')
    options=query(tab,'[role=option]',{'name':'.asset-title','kind':'.type-subtitle','selected':'@aria-selected'})
    matches=[r for r in options if r.get('name')==filename]
    if len(matches)!=1: raise Stop('已上传文件名在选择器中缺失或不唯一；不猜测')
    # FIND 规则直接匹配 .asset-title === filename，不受图标前缀（如 image / videocam）变化影响
    name=filename
    # 刚传完的文件 Flow 会自己选中（2026-11-10 Ego 下见到），再点会超时；没选中才点
    def chosen():
        rows=[r for r in query(tab,'[role=option]',{'name':'.asset-title','selected':'@aria-selected'}) if r.get('name')==filename]
        return len(rows)==1 and rows[0].get('selected')=='true'
    if not chosen():
        try: click(tab,name,role='option')
        except Stop:
            if not chosen(): raise
    if has(tab,'添加到提示'): click(tab,'添加到提示')
    q=quote(tab)
    if q['project']!=project or q['account']!=account: raise Stop('选择上传素材时账号或项目改变')
    bound=q.get('frames',[]) if slot in ('start','end') else [x['ref'] for x in q.get('ingredients',[])]
    if slot in ('start','end') and (len(bound)!=2 or not bound[0 if slot=='start' else 1]): raise Stop('上传文件未进入目标帧槽')
    if slot=='ingredient' and len(bound)!=prior_ingredients+1: raise Stop('上传文件未新增到素材槽')
    return {'status':'attached','slot':slot,'filename':filename,'quote':q}

def expected_asset(tab):
    snap=snapshot(tab)
    match=re.search(r'/edit/([0-9a-f-]{36})',current_url(snap))
    if not match: raise Stop('未进入视频详情')
    text=call('network',tab,body='rpcids=Zzl0ze',maxBody=100000)
    for line in text.splitlines():
        if line.startswith('[["wrb.fr"'):
            for item in json.loads(line):
                if len(item)>2 and item[1]=='Zzl0ze':
                    data=json.loads(item[2])
                    for record in data[1] or []:
                        if record[0]==match[1]: return record[3][4]
    raise Stop('网页详情与资产 ID 无法核对；不猜测下载对象')

def rpc_payloads(text, rpc):
    for line in text.splitlines():
        if line.startswith('[["wrb.fr"'):
            for item in json.loads(line):
                if len(item)>2 and item[1]==rpc and isinstance(item[2],str):
                    yield json.loads(item[2])

def project_records(tab):
    text=call('network',tab,body='rpcids=Zzl0ze',maxBody=100000)
    records=[]
    for data in rpc_payloads(text,'Zzl0ze'):
        prompts={};thumbnails={}
        for detail in (data[2] if len(data)>2 else []) or []:
            try: asset=detail[0]
            except (IndexError,TypeError): continue
            try: prompt=detail[5][1]
            except (IndexError,TypeError): prompt=None
            try: thumbnail=detail[5][5]
            except (IndexError,TypeError): thumbnail=None
            if isinstance(asset,str) and isinstance(prompt,str): prompts[asset]=prompt
            if isinstance(asset,str) and isinstance(thumbnail,str):
                u=urlsplit(thumbnail)
                if u.scheme=='https' and u.hostname in ('flow.google.com','lh3.googleusercontent.com') and u.path.startswith('/asb/'):
                    thumbnails[asset]=u.path
        for record in data[1] or []:
            try:
                scene,title,asset,origin=record[0],record[3][0],record[3][4],record[3][5]
            except (IndexError,TypeError): continue
            if all(isinstance(v,str) for v in (scene,title,asset)) and re.fullmatch(r'[0-9a-f-]{36}',asset):
                records.append({'scene':scene,'title':title,'asset':asset,'origin':origin if isinstance(origin,str) else None,'prompt':prompts.get(asset),'thumbnail_path':thumbnails.get(asset)})
    if len({r['asset'] for r in records})!=len(records): raise Stop('项目资产清单存在重复编号；暂停')
    return records

def project_video_assets(tab):
    """Match visible video cards to Flow's own project metadata, without opening cards."""
    cards=query(tab,'flow-grid-tile-container:has(flow-video-tile)',{'label':'@aria-label','thumb':'img.thumbnail@src'})
    # 卡片上限 100（一个项目里视频多了也继续用；认新视频靠项目元数据 + 原提示词绑定，不只靠卡片）
    if not cards or len(cards)>MAX_CARDS: raise Stop(f'项目里可见视频超过 {MAX_CARDS} 条；新建一个项目再用')
    labels=[row.get('label') for row in cards]
    if any(not label for label in labels): raise Stop('视频卡片没有名称；停止以免匹配错资产')
    records=project_records(tab)
    result=[];seen=Counter();pending=[]
    for card in cards:
        label=card['label']
        match=[r for r in records if r['title']==label or (label.endswith('…') and r['title'].startswith(label[:-1]))]
        if len(match)==1: result.append({**match[0],'label':label});continue
        if len(match)<2 or not all(r['title']==label for r in match):
            raise Stop('项目资产清单与可见视频无法唯一对应；只核对原任务，不重提')
        seen[label]+=1
        thumb_path=urlsplit(card.get('thumb') or '').path
        thumbnail_match=[r for r in match if thumb_path and r.get('thumbnail_path')==thumb_path]
        if len(thumbnail_match)==1:
            result.append({**thumbnail_match[0],'label':label,'position':seen[label]})
            continue
        pending.append((card,label,seen[label],match))
    for card,label,position,match in pending:
        # 同名卡片缩略图还没加载：剩下的同名记录只有一条、同名未认卡片也只有这一张时，按排除法认（不点开）
        left=[r for r in match if r['asset'] not in {x['asset'] for x in result}]
        if len(left)==1 and sum(1 for c in pending if c[1]==label)==1:
            result.append({**left[0],'label':label,'position':position});continue
        selector='flow-grid-tile-container[aria-label='+json.dumps(label,ensure_ascii=False)+']'
        call('click',tab,selector=selector,nth=position-1)
        wait_detail(tab)
        try:
            asset=expected_asset(tab)
            picked=[r for r in match if r['asset']==asset]
            if len(picked)!=1: raise Stop('重名视频详情资产与项目清单不符')
            result.append({**picked[0],'label':label,'position':position})
        finally: click(tab,'返回按钮，用于前往上一页')
    if len({r['asset'] for r in result})!=len(result): raise Stop('视频资产编号重复；暂停人工核对')
    return result

def project_image_assets(tab):
    """Generated image cards have a full signed image URL and a media ID; uploads do not."""
    rows=query(tab,'flow-grid-tile-container:has(flow-image-tile)',
               {'label':'@aria-label','asset':'img@data-media-id','url':'img@src'})
    if len(rows)>40: raise Stop('当前项目图片过多，无法可靠枚举；请使用专用小项目')
    records={r['asset']:r for r in project_records(tab)}
    result=[]
    for row in rows:
        u=urlsplit(row.get('url') or '')
        asset=row.get('asset')
        if re.fullmatch(r'[0-9a-f-]{36}',str(asset)) and records.get(asset,{}).get('origin'):
            full=row['url'] if u.scheme=='https' and u.hostname=='flow-content.google' and u.path=='/image/'+asset else None
            result.append({'asset':asset,'title':row.get('label'),'url':full})
    if len({r['asset'] for r in result})!=len(result): raise Stop('图片资产编号重复；暂停核对')
    return result

def project_all_asset_ids(tab):
    return [r['asset'] for r in project_records(tab)]

def public_assets(rows,kind):
    return [{'asset':r['asset'],'title':r.get('title'),'kind':kind,
             **({'source':'generated' if r.get('origin') else 'uploaded'} if kind=='video' else {})}
            for r in rows]

def visible_new_image_ids(tab,baseline):
    rows=query(tab,'flow-grid-tile-container:has(flow-image-tile)',{'asset':'img@data-media-id'})
    return [r['asset'] for r in rows if re.fullmatch(r'[0-9a-f-]{36}',str(r.get('asset'))) and r['asset'] not in baseline]

def strings(value):
    if isinstance(value,str): yield value
    elif isinstance(value,list):
        for item in value: yield from strings(item)
    elif isinstance(value,dict):
        for item in value.values(): yield from strings(item)

def network_video(tab):
    # Several cards can reuse cached responses; latest response is not necessarily this card.
    out={}
    for index in range(10):
        try: text=call('network',tab,body='rpcids=as29s',index=index,maxBody=20000)
        except Stop as e:
            if 'NO_MATCH' in str(e): break
            raise
        for payload in rpc_payloads(text,'as29s'):
            for url in strings(payload):
                u=urlsplit(url)
                if u.scheme!='https' or u.hostname!='flow-content.google' or not u.path.startswith('/video/'): continue
                asset=u.path.split('/')[-1]
                if re.fullmatch(r'[0-9a-f-]{36}',asset) and asset not in out:
                    out[asset]={'asset':asset,'title':None,'url':url}
    return list(out.values())

def videos(tab, hydrate=False):
    rows=query(tab,'flow-grid-tile-container:has(flow-video-tile)',{'label':'@aria-label','src':'video@src','title':'.footer-title'})
    out={}
    for r in rows:
        u=urlsplit(r.get('src') or '')
        if u.scheme=='https' and u.hostname=='flow-content.google' and u.path.startswith('/video/'):
            asset=u.path.split('/')[-1]
            out[asset]={'asset':asset,'title':r.get('title'),'url':r['src']}
    if hydrate:
        if len(rows)>MAX_CARDS: raise Stop(f'项目里可见视频超过 {MAX_CARDS} 条；新建一个项目再用')
        labels=[r.get('label') for r in rows]
        if any(not label for label in labels) or len(labels)!=len(set(labels)): raise Stop('视频卡片没有唯一名称；停止以免下载错视频')
        for label in labels:
            selector='flow-grid-tile-container[aria-label='+json.dumps(label,ensure_ascii=False)+']'
            call('click',tab,real=True,selector=selector)
            wait_detail(tab)
            try:
                end=time.time()+10
                while time.time()<end:
                    expected=expected_asset(tab)
                    found=[v for v in network_video(tab) if v['asset']==expected]
                    if found:
                        for r in found: out[r['asset']]=r
                        break
                    time.sleep(1)
                else: raise Stop('无法从网页已产生的响应取得视频地址')
            finally:
                click(tab,'返回按钮，用于前往上一页')
        if len(out)!=len(rows): raise Stop('可见卡片与视频地址无法一一对应；暂停人工核对')
    return list(out.values())

def verify(path):
    path=Path(path)
    if not path.is_file(): raise Stop('视频文件不存在')
    with path.open('rb') as f: head=f.read(4096)
    if b'<Code>AccessDenied</Code>' in head: raise Stop('下载被服务器拒绝（AccessDenied）；请本人检查 Flow 下载权限，不自动重试或重新生成')
    if head.lstrip().startswith((b'<?xml',b'<Error',b'<!DOCTYPE',b'<html')): raise Stop('下载返回错误文档，不是视频')
    r=subprocess.run(['ffprobe','-v','error','-show_entries','format=duration,size:stream=codec_name,codec_type,width,height','-of','json',str(path)],capture_output=True,text=True,timeout=30)
    if r.returncode: raise Stop('下载内容不是可解析视频')
    info=json.loads(r.stdout)
    if not any(s.get('codec_type')=='video' for s in info.get('streams',[])) or float(info['format']['duration'])<=0: raise Stop('文件没有有效视频流')
    r=subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(path),'-f','null','-'],capture_output=True,text=True,timeout=90)
    if r.returncode: raise Stop('视频完整解码失败')
    return info

def verify_image(path):
    path=Path(path)
    if not path.is_file(): raise Stop('图片文件不存在')
    with path.open('rb') as f: head=f.read(4096)
    if head.lstrip().startswith((b'<?xml',b'<Error',b'<!DOCTYPE',b'<html')): raise Stop('下载返回错误文档，不是图片')
    r=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_type,codec_name,width,height','-of','json',str(path)],capture_output=True,text=True,timeout=30)
    if r.returncode: raise Stop('下载内容不是可解析图片')
    info=json.loads(r.stdout)
    frames=[s for s in info.get('streams',[]) if s.get('codec_type')=='video' and s.get('width',0)>0 and s.get('height',0)>0]
    if len(frames)!=1: raise Stop('图片没有唯一的有效画面')
    r=subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(path),'-frames:v','1','-f','null','-'],capture_output=True,text=True,timeout=30)
    if r.returncode: raise Stop('图片完整解码失败')
    return {'width':frames[0]['width'],'height':frames[0]['height'],'codec':frames[0]['codec_name']}

def verify_file(path):
    with Path(path).open('rb') as f: magic=f.read(16)
    if magic.startswith((b'\xff\xd8\xff',b'\x89PNG\r\n\x1a\n',b'RIFF')): return {'kind':'image',**verify_image(path)}
    return {'kind':'video',**verify(path)}

def register_rendition(job_id,path,resolution,asset):
    j=get(job_id)
    if j['status']!='complete' or j.get('kind','video')!='video' or j.get('asset')!=asset:
        raise Stop('只能为已完成且资产编号匹配的单条视频登记高清文件')
    path=Path(path).expanduser().resolve()
    info=verify(path)
    video=next(s for s in info['streams'] if s.get('codec_type')=='video')
    if min(video['width'],video['height'])!=int(resolution): raise Stop('文件实际分辨率与登记规格不符')
    original=j.get('media',{}).get('format',{}).get('duration')
    if original and abs(float(info['format']['duration'])-float(original))>1:
        raise Stop('高清文件时长与原任务视频差异过大，未登记')
    record={'asset':asset,'resolution':resolution,'file':str(path),'bytes':path.stat().st_size,
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'media':info,'source':'Flow 网页原生保存后验证'}
    existing=j.setdefault('renditions',{}).get(resolution)
    if existing and existing['sha256']!=record['sha256']: raise Stop('同规格已有不同文件记录，未覆盖')
    j['renditions'][resolution]=record
    put(j)
    return record

def current_url(snap):
    match=re.search(r'^# .* — (https://[^\s]+)$',snap,re.M)
    return match[1] if match else ''

def observed_media_urls(tab):
    try: text=call('network',tab,match='flow-content')
    except Stop as e:
        if 'NO_MATCH' in str(e): return []
        raise
    return re.findall(r'200\s+GET\s+\S+\s+(https://flow-content[.]google/video/[^\s]+)',text)

def wait_detail(tab, timeout=12):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if '/edit/' in current_url(snapshot(tab)): return
        time.sleep(0.5)
    raise Stop('打开视频详情超时；不重复点击')

def open_asset(tab,asset):
    matches=[r for r in project_video_assets(tab) if r['asset']==asset]
    if len(matches)!=1: raise Stop('当前可见项目中未找到唯一目标资产，未下载')
    label=json.dumps(matches[0]['label'],ensure_ascii=False)
    selector='flow-grid-tile-container[aria-label='+label+']'
    # 同名卡片按页面先后数（Ego 桥的 nth），不再用 CSS :nth-child（新版页面每张卡各有一层外壳，数不准）
    call('click',tab,selector=selector,**({'nth':matches[0]['position']-1} if matches[0].get('position') else {}))
    wait_detail(tab)
    if expected_asset(tab)!=asset:
        click(tab,'返回按钮，用于前往上一页')
        raise Stop('打开的详情与目标资产编号不一致；未下载')

def fetch_media(tab,url,temp,kind='video'):
    try: result=json.loads(call('fetch',tab,url=url,path=str(temp),kind=kind))
    except ValueError: raise Stop('下载桥没有返回有效结果')
    if not result.get('ok'):
        code=result.get('status')
        raise Stop('下载被服务器拒绝（HTTP %s），暂停，不重新生成' % code if code in (401,403) else '下载失败：'+str(result.get('reason')))
    return result

def upload_media(tab,path):
    # 按钮名 2026-11-10 起是「upload 上传媒体」（原来「upload 上传媒体内容」）
    try: result=json.loads(call('upload',tab,path=str(path),find={'role':'button','name':'upload 上传媒体'}))
    except ValueError: raise Stop('上传桥没有返回有效结果；请先检查资源列表，不重复上传')
    except Stop as e: raise Stop('上传失败（'+str(e)[:120]+'）；请先检查资源列表，不重复上传')
    if not result.get('ok'): raise Stop('上传桥失败；请先检查资源列表，不重复上传')
    return result

def download_image(tab,asset,path):
    if not re.fullmatch(r'[0-9a-f-]{36}',asset): raise Stop('无效图片资产编号')
    path=Path(path).expanduser().resolve()
    if path.exists(): raise Stop('目标文件已存在，不覆盖；请选择新路径')
    candidates=[r for r in project_image_assets(tab) if r['asset']==asset]
    if len(candidates)!=1: raise Stop('当前项目中未找到唯一图片资产；不猜测下载对象')
    url=candidates[0]['url']
    opened=False
    try:
        if not url:
            selector='flow-grid-tile-container:has(flow-image-tile img[data-media-id="'+asset+'"] )'
            if len(query(tab,selector))!=1: raise Stop('图片卡片无法按资产编号唯一定位')
            opened=True
            for attempt in range(3):
                call('click',tab,real=True,selector=selector)
                try:
                    wait_detail(tab,6)
                    break
                except Stop:
                    if attempt==2: raise
                    time.sleep(1)
            if expected_asset(tab)!=asset: raise Stop('图片详情与目标资产编号不一致；未下载')
            # Ego 下大图常比详情页地址晚出现，等它出来（最多 10 秒）
            # 2026-11-18：Flow 详情页大图地址由 /image/<资产编号> 改为 /asb/<签名 token>，两种前缀都接受；
            # 资产归属仍由上面的 expected_asset 校验，下载后再由 verify_image 解码兜底。
            for _ in range(20):
                sources=query(tab,f'img[alt="只读图片视图"], img[data-media-id="{asset}"]',{'src':'@src'})
                urls=list(dict.fromkeys(r['src'] for r in sources
                      if urlsplit(r.get('src') or '').path=='/image/'+asset
                      or urlsplit(r.get('src') or '').path.startswith('/asb/')))
                if urls: break
                time.sleep(0.5)
            if len(urls)!=1: raise Stop('详情页没有唯一完整图片地址；未下载')
            url=urls[0]
        from urllib.parse import parse_qs
        # 旧 /image/ 地址带 Expires 签名有效期；新 /asb/ 地址不带，交给下载状态码与解码校验兜底
        expiry=parse_qs(urlsplit(url).query).get('Expires')
        if expiry and (not expiry[0].isdigit() or int(expiry[0])<=time.time()+15):
            raise Stop('图片下载地址已失效；请刷新项目后核对原资产')
        path.parent.mkdir(parents=True,exist_ok=True)
        temp=path.with_name(path.name+'.part')
        if temp.exists(): raise Stop('发现未完成图片下载文件，请先人工核对')
        receipt=None
        # 优先走详情页「下载媒体内容 -> 原始大小」拿真 2K 原图，避免 /asb/ 缩略图仅有 288x512 WebP 导致清晰度骤降
        if opened and has(tab,'下载媒体内容'):
            try:
                dl_res=json.loads(call('menu-download',tab,item='原始大小',path=str(temp),timeout=90000))
                if dl_res.get('ok') and temp.is_file():
                    receipt=dl_res
            except Exception:
                if temp.exists(): temp.unlink(missing_ok=True)
                receipt=None
        if receipt is None:
            receipt=fetch_media(tab,url,temp,'image')
        info=verify_image(temp)
        extension={'image/jpeg':'.jpg','image/png':'.png','image/webp':'.webp'}.get((receipt.get('type') or '').split(';')[0].lower())
        if not extension:
            with temp.open('rb') as f:
                magic=f.read(16)
            if magic.startswith(b'\xff\xd8\xff'): extension='.jpg'
            elif magic.startswith(b'\x89PNG\r\n\x1a\n'): extension='.png'
            elif magic.startswith(b'RIFF') and b'WEBP' in magic: extension='.webp'
        if not extension: raise Stop('未知图片格式，保留临时文件供核对')
        if path.suffix.lower() not in ('',extension,'.jpeg' if extension=='.jpg' else extension):
            raise Stop('输出扩展名与真实图片格式不符，保留临时文件供核对')
        if not path.suffix: path=path.with_suffix(extension)
        os.link(temp,path)
        temp.unlink()
        return {'status':'complete','asset':asset,'file':str(path),'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'http_status':receipt['status'],'media':info}
    finally:
        if opened and '/edit/' in current_url(snapshot(tab)): click(tab,'返回按钮，用于前往上一页')

def download(tab,asset,path,resolution='720'):
    if not re.fullmatch(r'[0-9a-f-]{36}',asset): raise Stop('无效视频资产编号')
    path=Path(path).expanduser().resolve()
    if path.exists(): raise Stop('目标文件已存在，不覆盖；请选择新路径')
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.part.mp4')
    if temp.exists(): raise Stop('发现未完成下载文件，请先人工核对')
    open_asset(tab,asset)
    try:
        # 先找页面已拿到的地址静默下载；1080p 没有现成地址时走网页下载菜单，由 Ego 接住下载（不弹系统保存框）。
        suffix=asset+('_upsampled' if resolution=='1080' else '')
        url=None
        def valid(candidate):
            u=urlsplit(candidate)
            if u.scheme!='https' or u.hostname!='flow-content.google' or u.path!='/video/'+suffix: return False
            from urllib.parse import parse_qs
            expiry=parse_qs(u.query).get('Expires',['0'])[0]
            return expiry.isdigit() and int(expiry)>time.time()+15
        for index in range(10):
            try: text=call('network',tab,body='rpcids=as29s',index=index,maxBody=20000)
            except Stop as e:
                if 'NO_MATCH' in str(e): break
                raise
            for payload in rpc_payloads(text,'as29s'):
                for candidate in strings(payload):
                    if valid(candidate): url=candidate;break
                if url: break
            if url: break
        if not url:
            url=next((u for u in observed_media_urls(tab) if valid(u)),None)
        if not url and resolution in ('360','720'):
            # Playback asks Flow for its own preview media URL without triggering native download.
            if has(tab,'播放'): click(tab,'播放')
            end=time.monotonic()+8
            while time.monotonic()<end and not url:
                url=next((u for u in observed_media_urls(tab) if valid(u)),None)
                if not url: time.sleep(0.5)
        if not url and resolution=='1080':
            try: receipt=json.loads(call('menu-download',tab,item='1080p',path=str(temp),timeout=360000))
            except ValueError: raise Stop('1080p 下载没有返回有效结果；保留原任务，不重新生成')
        elif not url: raise Stop('当前页面没有有效的 '+resolution+'p 视频地址；不点网页下载菜单')
        else: receipt=fetch_media(tab,url,temp)
        info=verify(temp)
        video=next(s for s in info['streams'] if s.get('codec_type')=='video')
        if min(video['width'],video['height'])!=int(resolution): raise Stop('下载分辨率与请求不符，保留临时文件，不交付')
        os.link(temp,path) # Never overwrite even if another process created the target.
        temp.unlink()
        return {'status':'complete','asset':asset,'resolution':resolution,'file':str(path),'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'http_status':receipt['status'],'media':info}
    finally:
        if '/edit/' in current_url(snapshot(tab)):
            click(tab,'返回按钮，用于前往上一页')

def refresh_completed_listing(j):
    call('navigate',j['tab'],url=j['quote']['project'])
    end=time.monotonic()+20
    while time.monotonic()<end:
        snap=snapshot(j['tab'])
        if current_url(snap)==j['quote']['project'] and 'Google 账号' in snap:
            _,account=tabcheck(j['tab'],j['quote']['project'])
            if account!=j['quote']['account']: raise Stop('刷新后账号改变；暂停')
            listed=project_image_assets(j['tab']) if j.get('kind')=='image' else project_video_assets(j['tab'])
            if any(belongs_to_job(j,r) for r in listed):
                j['listing_refreshed']=True;put(j);return
        time.sleep(0.5)
    raise Stop('刷新后尚未发现新成品；保持原任务，不重提')

def requested_count(j):
    values=[int(s[1:]) for s in j['quote']['selected'] if re.fullmatch(r'x[1-4]',s.strip())]
    if len(values)!=1: raise Stop('报价中没有唯一生成数量')
    return values[0]

def belongs_to_job(j,asset_record):
    if asset_record['asset'] in j['baseline']: return False
    if j.get('kind')=='image': return True
    return bool(asset_record.get('origin')) and asset_record.get('prompt')==j.get('prompt')

def deliver(j):
    assets=j.get('assets') or ([j['asset']] if j.get('asset') else [])
    if len(assets)!=requested_count(j): raise Stop('任务资产数与批准数量不符；不猜测交付')
    receipts=j.get('results',[])
    if len(receipts)>len(assets): raise Stop('已记录文件数量超过资产数')
    for i in range(len(receipts)):
        if receipts[i].get('asset')!=assets[i] or not Path(receipts[i]['file']).is_file():
            raise Stop('先前下载记录与本地文件不符；暂停人工核对')
        verify_file(receipts[i]['file'])
    for i,asset in enumerate(assets[len(receipts):],start=len(receipts)):
        stem=j['id'] if len(assets)==1 else f"{j['id']}-{i+1:02d}"
        result=download_image(j['tab'],asset,ROOT/'outputs'/stem) if j.get('kind')=='image' else download(j['tab'],asset,ROOT/'outputs'/(stem+('-1080' if j.get('output_resolution')=='1080' else '')+'.mp4'),j.get('output_resolution','720'))
        receipts.append(result);j['results']=receipts;put(j)
    j['status']='complete'
    if len(receipts)==1: j.update(receipts[0])
    else: j['files']=[r['file'] for r in receipts]
    if j.get('reconciliation'): j['recovered_from']=j.pop('reconciliation')
    j.pop('reason',None);put(j)
    return j

def watch(j,timeout):
    end=time.time()+timeout
    while time.time()<end:
        _, account = tabcheck(j['tab'],j['quote']['project'])
        if account != j['quote']['account']: raise Stop('账号已改变；返回原账号再 recover')
        pending=query(j['tab'],'flow-pending-tile')
        if pending:
            j['pending_seen']=True;j['status']='running';put(j)
            time.sleep(5)
            continue
        s_now=snapshot(j['tab'])
        fail_pat=r'生成失败|无法生成|生成出错|generation failed|This result was blocked|was blocked because|我们将退还本次生成的费用|违反.*政策|不符合.*政策'
        fail_hits=re.findall(fail_pat,s_now,re.I)
        if len(fail_hits)>int(j.get('baseline_fail_count',0)):
            err_lines=[ln.strip() for ln in s_now.splitlines() if re.search(r'失败|无法生成|出错|政策|违反|blocked|prominent|refund|退还|fail',ln,re.I) and not ln.strip().startswith('#')]
            detail=(' — '+' | '.join(dict.fromkeys(err_lines[:3]))) if err_lines else ''
            j['status']='failed';j['reason']=f'页面显示生成失败{detail}；不自动重试';put(j);return j
        kind=j.get('kind','video')
        try:
            current=project_image_assets(j['tab']) if kind=='image' else project_video_assets(j['tab'])
        except Stop:
            if not j.get('pending_seen'):
                j['status']='submitted';put(j)
                time.sleep(5)
                continue
            if j.get('listing_refreshed'): raise
            refresh_completed_listing(j)
            current=project_image_assets(j['tab']) if kind=='image' else project_video_assets(j['tab'])
        fresh=[r for r in current if belongs_to_job(j,r)]
        if not fresh and kind=='image' and visible_new_image_ids(j['tab'],j['baseline']):
            if j.get('listing_refreshed'): raise Stop('新图片卡片可见但项目元数据仍未同步；保持原任务核对')
            refresh_completed_listing(j)
            current=project_image_assets(j['tab'])
            fresh=[r for r in current if belongs_to_job(j,r)]
        if not fresh:
            s=snapshot(j['tab'])
            if re.search(r'prominent person|result was blocked|退还本次生成的费用',s,re.I):
                j['status']='failed';j['reason']='This result was blocked because it may include a prominent person (Google Flow 安全拦截并已退还费用；不自动重试)';put(j);return j
            if re.search(r'生成失败|无法生成|生成出错|generation failed',s,re.I):
                j['status']='failed';j['reason']='页面显示生成失败；不自动重试';put(j);return j
            j['status']='submitted';put(j)
            time.sleep(5)
            continue
        expected=requested_count(j)
        if len(fresh)==expected:
            # Shared entry serializes generation; external human/tool edits remain a limitation.
            j['assets']=[r['asset'] for r in fresh];j['asset']=j['assets'][0] if expected==1 else None
            j['status']='generated';put(j)
            return deliver(j)
        if len(fresh)>expected: raise Stop('新成品数量超过批准数量，无法唯一归属；人工核对，不重试生成')
        j['status']='submitted';put(j)
        time.sleep(5)
    j['status']='uncertain';j['reason']='等待超时；使用 recover 核对原任务，不重复提交';put(j);return j

def local_reference(path,role,web_ref):
    p=Path(path).expanduser().resolve()
    if not p.is_file(): raise Stop(role+'本地文件不存在')
    return {'role':role,'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'web_ref':web_ref}

def validate_references(j):
    refs=j.get('references') or ([j['reference']] if j.get('reference') else [])
    for ref in refs:
        p=Path(ref['path'])
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=ref['sha256']:
            raise Stop(ref.get('role','起始图')+'本地文件已改变或丢失，未提交')

def reconcile(j):
    if j['status']!='uncertain': return j
    _,account=tabcheck(j['tab'],j['quote']['project'])
    if account!=j['quote']['account']: raise Stop('原任务账号已改变；无法对账')
    if query(j['tab'],'flow-pending-tile'):
        j['reason']='页面仍有待完成生成；保持原任务，不提交新任务';put(j);return j
    current=project_image_assets(j['tab']) if j.get('kind')=='image' else project_video_assets(j['tab'])
    fresh=[r for r in current if belongs_to_job(j,r)]
    if not fresh and j.get('kind')=='image' and visible_new_image_ids(j['tab'],j['baseline']):
        refresh_completed_listing(j)
        current=project_image_assets(j['tab'])
        fresh=[r for r in current if belongs_to_job(j,r)]
    if len(fresh)==requested_count(j):
        j['assets']=[r['asset'] for r in fresh];j['asset']=j['assets'][0] if len(fresh)==1 else None
        j['status']='generated';put(j);return deliver(j)
    if fresh: raise Stop('原任务出现部分成品；保持 uncertain，不提交新任务')
    j['reconciled_at']=time.time();j['reconciliation']='页面无待完成卡片，也无与原提示词匹配的新资产；费用仍未知'
    put(j);return j

def work(timeout,request_id=None,allow_unresolved=False):
    with lock():
        jobs=alljobs()
        active=[j for j in jobs if j['status'] in ACTIVE]
        queued=[j for j in jobs if j['status']=='queued']
        if request_id:
            queued=[j for j in queued if j['id']==request_id]
            if not queued: raise Stop('指定编号不是排队任务')
        if not queued: return {'status':'idle'}
        j=queued[0]
        if active:
            if not (request_id and allow_unresolved and all(x['status']=='uncertain' and x.get('kind')=='video' for x in active)):
                raise Stop('存在未确认完成的任务 '+active[0]['id']+'；先 reconcile/recover')
            now=time.time()
            if any(now-x.get('reconciled_at',0)>300 or now-x['created']<1800 or x.get('prompt')==j.get('prompt') for x in active):
                raise Stop('原任务未在最近 5 分钟对账、等待不足 30 分钟或提示词重复；未提交')
            j['unresolved_predecessors']=[x['id'] for x in active]
            put(j)
        try:
            validate_references(j)
            q=restore_approved(j['tab'],j['quote'])
            if q['fingerprint']!=j['quote']['fingerprint']: raise Stop('账号、模型、费用或参数改变；需要新的报价批准')
            requested_count(j)
            kind='image' if any('图片' in s for s in q['selected']) else 'video' if any('视频' in s for s in q['selected']) else None
            if not kind: raise Stop('无法判定当前生成类型')
            if kind!=j['kind']: raise Stop('生成类型与入队报价不一致')
            if query(j['tab'],'flow-pending-tile'): raise Stop('页面已有进行中的生成，先完成原任务')
            close_settings(j['tab'])
            j['baseline']=project_all_asset_ids(j['tab'])
            fail_pat=r'生成失败|无法生成|生成出错|generation failed|This result was blocked|was blocked because|我们将退还本次生成的费用|违反.*政策|不符合.*政策'
            j['baseline_fail_count']=len(re.findall(fail_pat,snapshot(j['tab']),re.I))
            if restore_approved(j['tab'],j['quote'])['fingerprint']!=j['quote']['fingerprint']: raise Stop('页面导航后报价改变，未提交')
            close_settings(j['tab'])
            prompt=query(j['tab'],'[contenteditable=true][aria-label="您希望创作什么？"]')
            if prompt and prompt[0] and prompt[0]!=j['prompt']: raise Stop('提示框有其他内容，不覆盖')
            if prompt!=[j['prompt']]:
                call('type',j['tab'],real=True,find={'role':'textbox','name':'您希望创作什么？'},text=j['prompt'])
            check=query(j['tab'],'[contenteditable=true][aria-label="您希望创作什么？"]')
            if check!=[j['prompt']]: raise Stop('提示词读回不一致，未提交')
            j['submit_attempted']=True
            j['status']='submitting';put(j) # Commit before the only credit-consuming click.
            click(j['tab'],'开始生成')
            j['submit_click_returned']=True;j['status']='submitted';put(j)
            return watch(j,timeout)
        except Exception as e:
            j['status']='generated' if j.get('assets') or j.get('asset') else ('uncertain' if j['status'] in ACTIVE else 'blocked')
            j['reason']=str(e);put(j);return j

def tab_arg(v):
    if not re.fullmatch(TAB_RE,v): raise argparse.ArgumentTypeError('--tab 填 Ego 页标签，如 p1（先 hualun-flow tabs 看）')
    return v

def page_errors(tab):
    # huashu 快照会标「⚠️ 页面提示 · error」；Ego 没有这层，直接读提示框里的报错元素
    return [t for t in query(tab,'flow-prompt-box [role=alert], flow-prompt-box mat-error, flow-ingredient-bar [class*=error]') if t]

def main():
    p=argparse.ArgumentParser(description='hualun-flow | AI训练师花伦')
    sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('tabs')
    a=sub.add_parser('open');a.add_argument('--url',default='https://flow.google.com/');a.add_argument('--new-project',action='store_true')
    a=sub.add_parser('status');a.add_argument('--id');a.add_argument('--summary',action='store_true')
    for name in ('quote','assets'):
        a=sub.add_parser(name);a.add_argument('--tab',type=tab_arg,required=True)
        if name=='quote':a.add_argument('--duration',type=int,choices=(4,6,8,10))
        if name=='assets':a.add_argument('--kind',choices=('video','image'),default='video')
    a=sub.add_parser('configure');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--kind',choices=('video','image'));a.add_argument('--mode',choices=('frames','ingredients'));a.add_argument('--model');a.add_argument('--aspect',choices=('16:9','9:16','4:3','1:1','3:4'));a.add_argument('--resolution',choices=('360','720'));a.add_argument('--duration',type=int,choices=range(1,16),metavar='秒');a.add_argument('--count',type=int,choices=(1,2,3,4))
    a=sub.add_parser('attach');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--slot',choices=('start','end','ingredient'),required=True);a.add_argument('--asset',required=True)
    a=sub.add_parser('attach-file');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--slot',choices=('start','end','ingredient'),required=True);a.add_argument('--file',required=True);a.add_argument('--own-media',action='store_true',help='本人拍的视频/本人照片：自动点 Flow 使用权声明的「我同意」')
    a=sub.add_parser('clear-frame');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--slot',choices=('start','end'),required=True)
    a=sub.add_parser('clear-ingredients');a.add_argument('--tab',type=tab_arg,required=True)
    a=sub.add_parser('select-uploaded');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--slot',choices=('start','end','ingredient'),required=True);a.add_argument('--filename',required=True)
    a=sub.add_parser('enqueue');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--prompt-file',required=True);a.add_argument('--quote-file',required=True);a.add_argument('--approve-credits',type=int,required=True);a.add_argument('--request-id',required=True);a.add_argument('--start-image-file');a.add_argument('--end-image-file');a.add_argument('--ingredient-file',action='append',default=[]);a.add_argument('--output-resolution',choices=('360','720','1080'))
    a=sub.add_parser('work');a.add_argument('--timeout',type=int,default=180);a.add_argument('--request-id');a.add_argument('--allow-unresolved',action='store_true')
    a=sub.add_parser('retry-preflight');a.add_argument('id');a.add_argument('--tab',type=tab_arg)
    a=sub.add_parser('recover');a.add_argument('id');a.add_argument('--timeout',type=int,default=180)
    a=sub.add_parser('reconcile');a.add_argument('id')
    a=sub.add_parser('abandon');a.add_argument('id');a.add_argument('--reason',required=True)
    a=sub.add_parser('download');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--asset',required=True);a.add_argument('--output',required=True);a.add_argument('--resolution',choices=['360','720','1080'],default='720')
    a=sub.add_parser('download-image');a.add_argument('--tab',type=tab_arg,required=True);a.add_argument('--asset',required=True);a.add_argument('--output',required=True)
    a=sub.add_parser('register-rendition');a.add_argument('id');a.add_argument('--asset',required=True);a.add_argument('--file',required=True);a.add_argument('--resolution',choices=('720','1080'),required=True)
    a=sub.add_parser('verify');a.add_argument('file')
    a=p.parse_args()
    if a.cmd=='tabs': print(call('tabs'));return
    if a.cmd=='open':
        if urlsplit(a.url).hostname not in ('flow.google.com','labs.google'): raise Stop('只打开 Flow 网址')
        print(call('open',url=a.url,newProject=a.new_project));return
    if a.cmd=='status':
        jobs=[get(a.id)] if a.id else alljobs()
        if a.summary:
            jobs=[{'id':j['id'],'status':j['status'],'kind':j.get('kind','video'),'reason':j.get('reason'),
                   'file':j.get('file'),'files':j.get('files'),'asset':j.get('asset'),'assets':j.get('assets'),
                   'renditions':{k:v.get('file') for k,v in j.get('renditions',{}).items()},
                   'model':j.get('quote',{}).get('model'),'credits':j.get('quote',{}).get('credits')} for j in jobs]
        emit(jobs[0] if a.id else jobs);return
    if a.cmd=='verify': emit(verify_file(Path(a.file)));return
    if a.cmd=='enqueue':
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',a.request_id): raise Stop('request-id 只能用字母数字横线下划线')
        q=json.loads(Path(a.quote_file).read_text(encoding='utf-8'));fp=q.pop('fingerprint')
        if digest(q)!=fp: raise Stop('报价已被修改')
        q['fingerprint']=fp
        if q['credits']!=a.approve_credits: raise Stop('批准点数与报价不符')
        prompt=Path(a.prompt_file).read_text(encoding='utf-8').strip()
        if not prompt: raise Stop('提示词为空')
        references=[]
        if 'crop_free 帧' in q['selected']:
            frames=q.get('frames')
            if not frames:
                if not a.start_image_file or not q.get('start_frame_hash'): raise Stop('旧版帧报价缺起始图文件或页面指纹')
                references.append(local_reference(a.start_image_file,'起始图',q['start_frame_hash']))
            else:
                if not frames[0] or (a.end_image_file and not frames[1]): raise Stop('帧报价与起始/结束图不符')
                if a.start_image_file: references.append(local_reference(a.start_image_file,'起始图',frames[0]))
                if a.end_image_file: references.append(local_reference(a.end_image_file,'结束图',frames[1]))
        elif a.start_image_file or a.end_image_file: raise Stop('当前不是帧模式，不能绑定起始/结束图')
        ingredients=q.get('ingredients',[])
        if len(a.ingredient_file)>len(ingredients): raise Stop('本地素材文件数量多于网页已选素材')
        for i,p in enumerate(a.ingredient_file): references.append(local_reference(p,'素材'+str(i+1),ingredients[i]['ref']))
        reference=references[0] if len(references)==1 else None
        kind='image' if any('图片' in s for s in q['selected']) else 'video' if any('视频' in s for s in q['selected']) else None
        if not kind: raise Stop('报价中没有唯一生成类型')
        native='360' if '360p info' in q['selected'] else '720' if '720p' in q['selected'] else q.get('display_resolution')
        if kind=='video' and not native: raise Stop('视频报价缺少唯一原生分辨率')
        if kind=='image' and a.output_resolution: raise Stop('图片任务没有视频分辨率参数')
        output_resolution=a.output_resolution or native or '720'
        if kind=='video' and output_resolution not in (native,'1080'): raise Stop('交付规格与页面原生分辨率不符')
        j={'id':a.request_id,'created':time.time(),'tab':a.tab,'prompt':prompt,'quote':q,'reference':reference,'references':references,'kind':kind,'output_resolution':output_resolution,'status':'queued'}
        with db() as c:
            old=c.execute('SELECT data FROM jobs WHERE id=?',(j['id'],)).fetchone()
            if old:
                existing=json.loads(old[0])
                if existing['prompt']!=prompt or existing['quote']!=q or existing.get('output_resolution','720')!=output_resolution or existing.get('references',[])!=references:
                    raise Stop('同一 request-id 内容不同；拒绝覆盖')
                emit(existing);return
            c.execute('INSERT INTO jobs VALUES (?,?,?,?)',(j['id'],j['created'],j['status'],json.dumps(j,ensure_ascii=False)))
        emit(j);return
    if a.cmd=='work': emit(work(a.timeout,a.request_id,a.allow_unresolved));return
    with lock():
        if a.cmd=='quote': emit(set_duration(a.tab,a.duration) if a.duration else quote(a.tab))
        elif a.cmd=='configure': emit(configure(a.tab,a.kind,a.mode,a.model,a.aspect,a.resolution,a.duration,a.count))
        elif a.cmd=='attach': emit(attach_existing(a.tab,a.slot,a.asset))
        elif a.cmd=='attach-file': emit(attach_file(a.tab,a.slot,a.file,a.own_media))
        elif a.cmd=='clear-frame': emit(clear_frame(a.tab,a.slot))
        elif a.cmd=='clear-ingredients': emit(clear_ingredients(a.tab))
        elif a.cmd=='select-uploaded': emit(select_uploaded(a.tab,a.slot,a.filename))
        elif a.cmd=='assets':
            tabcheck(a.tab);rows=project_image_assets(a.tab) if a.kind=='image' else project_video_assets(a.tab)
            emit(public_assets(rows,a.kind))
        elif a.cmd=='download': tabcheck(a.tab);emit(download(a.tab,a.asset,a.output,a.resolution))
        elif a.cmd=='download-image': tabcheck(a.tab);emit(download_image(a.tab,a.asset,a.output))
        elif a.cmd=='register-rendition': emit(register_rendition(a.id,a.file,a.resolution,a.asset))
        elif a.cmd=='retry-preflight':
            j=get(a.id)
            if j['status']!='blocked' or j.get('submit_attempted') or j.get('asset') or j.get('reason') not in ('提示词读回不一致，未提交','提示框有其他内容，不覆盖','浏览器返回结构变化，停止解析，不猜测页面状态'):
                raise Stop('只有确认未提交的提示词预检失败可以恢复；其他状态不得重提')
            if a.tab is not None:
                project,account=tabcheck(a.tab)
                if project!=j['quote']['project'] or account!=j['quote']['account']: raise Stop('新标签页账号或项目不符')
                j['tab']=a.tab
            j['status']='queued';j.pop('reason',None);put(j);emit(j)
        elif a.cmd=='recover':
            j=get(a.id)
            if j['status']=='generated': emit(deliver(j));return
            if j['status'] not in ACTIVE: emit(j);return
            try: emit(watch(j,a.timeout))
            except Exception as e: j['status']='uncertain';j['reason']=str(e);put(j);emit(j)
        elif a.cmd=='reconcile': emit(reconcile(get(a.id)))
        elif a.cmd=='abandon':
            # 用户决定不再追查的 uncertain 任务（2026-10-29 加）：不算成功也不算失败，费用仍未知；只是不再挡后面的任务
            j=get(a.id)
            if j['status']!='uncertain': raise Stop('只有 uncertain 的任务能放弃追查')
            j['status']='abandoned';j['abandoned_at']=time.time();j['reason']='用户决定放弃追查（费用未知）：'+a.reason;put(j);emit(j)
if __name__=='__main__':
    try: main()
    except (Stop,AssertionError,OSError,ValueError,subprocess.TimeoutExpired) as e: emit({'status':'blocked','reason':str(e)});sys.exit(2)
