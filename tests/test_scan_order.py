"""扫描素材时的等待顺序（2026-12-05）。

扫描素材（打开页面、点「扫描相机」、删本地文件之后）要读两份列表：相机文件 /api/files 和本地素材 /api/local-files。
相机列表每次都现探测相机，相机没连着时得等连接超时（绿联真机实测 1~2 秒）。以前两份列表一起等、一起画，
所以相机没连着的时候，打开页面头几秒里本地素材库是空的、相册下拉里什么都没有，选片标记和标签也不在。

另一件：相册项目列表原先只在「本页新建 / 保存 / 删除项目」之后才读，刷新页面或换一台设备打开，
之前保存的项目在相册下拉里看不到。

这里把 scan() 的源码抽出来放在 node 里跑，fetch 换成可控的替身（相机那个请求由测试决定什么时候回来），
验证画的先后顺序。
"""
import json
import os
import re
import subprocess
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用：拿旧写法的版本跑，测试必须失败）
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')


def _script():
    with open(TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', html).group(1)


def _between(script, start, end):
    """取 start（含）到 end（不含）之间的源码，两处都必须正好出现一次"""
    if script.count(start) != 1 or script.count(end) != 1:
        raise AssertionError('取源码的锚点不唯一：%r ×%d，%r ×%d' % (start, script.count(start), end, script.count(end)))
    i = script.index(start)
    return script[i:script.index(end, i)]


def _scan_js():
    return _between(_script(), 'async function scan(){', 'function openPrev(it){')


def _node(body):
    if subprocess.run(['which', 'node'], capture_output=True).returncode != 0:
        raise unittest.SkipTest('node is not installed in this environment')
    return subprocess.run(['node', '-e', body], capture_output=True, text=True, timeout=60)


# scan() 依赖的外部东西：界面元素、请求、读选片 / 标签 / 项目、把列表画出来。测试里都换成替身，只记下调用顺序
STUBS = r"""
var FILES=[],LOCAL=[],log=[],pills=[],els={},camRes=null,camRej=null,localFail=false;
var CAM={connected:true,items:[{name:'VID_1.mp4'},{name:'VID_2.mp4'}]};
var LOCAL_ITEMS=[{name:'a.mp4'},{name:'b.jpg'},{name:'c.mp4'}];
function $(id){return els[id]||(els[id]={disabled:false,textContent:''})}
function tr(k){return k}
function fetch(u){
  log.push('fetch:'+u);
  if(u==='/api/files')return new Promise(function(res,rej){camRes=res;camRej=rej});
  if(localFail)return Promise.reject(new Error('local list failed'));
  return Promise.resolve({json:function(){return Promise.resolve({items:LOCAL_ITEMS})}});
}
async function loadPicks(){log.push('picks')}
async function loadTags(){log.push('tags')}
async function loadProjects(){log.push('projects');refreshAlbumSel()}
function refreshTagControls(){log.push('tagControls')}
function renderTagBar(){log.push('tagBar')}
function refreshAlbumSel(){log.push('albumSel')}
function renderLocal(){log.push('renderLocal:'+LOCAL.length);updateMetrics()}   // 真函数画完会更新统计数字（见 RenderLocalTests）
function setPill(el,text,cls){pills.push(text+':'+cls)}
function render(keep){log.push('render:'+(keep===true?'skipLocal':'all'))}
function updateMetrics(){log.push('metrics')}
function snap(){return {log:log.slice(),pills:pills.slice(),files:FILES.slice(),local:LOCAL.length,
  btn:{disabled:els.bScan.disabled,text:els.bScan.textContent}}}
function tick(ms){return new Promise(function(r){setTimeout(r,ms)})}
async function runOnce(o){
  o=o||{};log=[];pills=[];els={};FILES=[];LOCAL=[];camRes=null;camRej=null;localFail=!!o.localFail;
  var p=scan();
  await tick(30);                                      // 本地那份请求是立刻回来的；相机那份还悬着
  var mid=snap();
  if(o.cam==='late')camRes({json:function(){return Promise.resolve(o.payload||CAM)}});
  if(o.cam==='fail')camRej(new Error('probe timed out'));
  await p;
  var after=snap();
  // 扫描已经结束了相机请求才回来 / 才失败：不能变成没人处理的拒绝把页面脚本打断
  if(o.cam==='after')camRes({json:function(){return Promise.resolve(CAM)}});
  if(o.cam==='after-fail')camRej(new Error('late'));
  if(o.cam==='after'||o.cam==='after-fail'){await tick(30);after=snap()}
  return {mid:mid,after:after};
}
"""


def _run(opts):
    body = STUBS + _scan_js() + '\nvar OPTS=' + json.dumps(opts) + ';\n' + (
        '(async function(){console.log(JSON.stringify(await runOnce(OPTS)))})()'
        '.catch(function(e){console.error(e&&e.stack||e);process.exit(3)});')
    out = _node(body)
    # node 遇到没人处理的 Promise 拒绝会直接报错退出：这里连退出码一起看
    if out.returncode != 0:
        raise AssertionError('node 退出码 %d\n%s' % (out.returncode, out.stderr[-1500:]))
    return json.loads(out.stdout.strip().splitlines()[-1])


class ScanOrderTests(unittest.TestCase):

    def test_local_library_is_drawn_while_the_camera_is_still_being_probed(self):
        r = _run({'cam': 'late'})
        mid = r['mid']
        self.assertIn('fetch:/api/files', mid['log'])              # 相机那份请求已经发出去了，只是还没回来
        self.assertEqual(mid['files'], [])
        self.assertIn('renderLocal:3', mid['log'], '相机还没应答时本地素材库就该画出来：%s' % mid['log'])
        for step in ('picks', 'tags', 'projects', 'albumSel', 'tagControls', 'tagBar'):
            self.assertIn(step, mid['log'])
        self.assertFalse(any(x.startswith('render:') for x in mid['log']), '相机列表还没回来，不该去画相机页')
        self.assertEqual(mid['btn'], {'disabled': True, 'text': 'scanning'})
        after = r['after']
        self.assertIn('render:skipLocal', after['log'])
        # 本地库画完统计数字跟着更新；相机那部分（可见数、相机文件数）等相机列表回来、画相机页时再更新
        self.assertEqual(after['log'].count('metrics'), 1, after['log'])
        self.assertLess(after['log'].index('renderLocal:3'), after['log'].index('metrics'))
        self.assertEqual([x['name'] for x in after['files']], ['VID_1.mp4', 'VID_2.mp4'])
        self.assertEqual(after['pills'], ['cameraOnline:ok'])
        self.assertEqual(after['btn'], {'disabled': False, 'text': 'scanCamera'})

    def test_camera_list_arriving_does_not_redraw_the_local_library(self):
        # 相机列表可能一两秒后才回来，这时用户也许已经在本地库里翻到一半：重画会把滚动位置打回顶部
        r = _run({'cam': 'late'})
        self.assertEqual(r['after']['log'].count('renderLocal:3'), 1, r['after']['log'])
        self.assertNotIn('render:all', r['after']['log'])

    def test_camera_offline_is_reported_and_the_local_library_stays(self):
        r = _run({'cam': 'late', 'payload': {'connected': False, 'items': []}})
        after = r['after']
        self.assertEqual(after['pills'], ['cameraOffline:bad'])
        self.assertEqual(after['files'], [])
        self.assertEqual(after['local'], 3)
        self.assertIn('renderLocal:3', after['log'])
        self.assertEqual(after['btn'], {'disabled': False, 'text': 'scanCamera'})

    def test_camera_request_failing_still_leaves_the_local_library_drawn(self):
        r = _run({'cam': 'fail'})
        after = r['after']
        self.assertEqual(after['pills'], ['cameraError:bad'])
        self.assertIn('renderLocal:3', after['log'])
        self.assertEqual(after['files'], [])
        self.assertEqual(after['btn'], {'disabled': False, 'text': 'scanCamera'})

    def test_local_list_failing_shows_camera_error_and_frees_the_scan_button(self):
        for how in ('after', 'after-fail'):
            with self.subTest(camera=how):
                r = _run({'localFail': True, 'cam': how})
                after = r['after']
                self.assertEqual(after['pills'], ['cameraError:bad'])
                self.assertEqual(after['btn'], {'disabled': False, 'text': 'scanCamera'})
                self.assertFalse([x for x in after['log'] if x.startswith('render')], '本地列表都没读到，不该画任何列表')

    def test_saved_projects_are_read_on_every_scan(self):
        # 刷新页面、换一台设备打开：之前保存的相册项目要出现在相册下拉里
        r = _run({'cam': 'late'})
        self.assertEqual(r['after']['log'].count('projects'), 1, r['after']['log'])
        self.assertGreaterEqual(r['after']['log'].count('albumSel'), 1)
        # 项目在读到之后、本地库画出来之前才有机会进下拉
        self.assertLess(r['after']['log'].index('albumSel'), r['after']['log'].index('renderLocal:3'))


class RenderLocalTests(unittest.TestCase):
    """本地素材库每画一次，统计数字跟着更新一次。

    扫描素材时本地库可能在扫描还没走完时就被画出来（用户一点「本地已下载」页签就画）：真机上三个请求经网络要上百毫秒，
    这期间卡片已经有了、上面的「N 个」还是 0。把「更新统计」放进画本地库的函数里，谁调用都不会漏（2026-12-05 真机回归测到）"""

    @staticmethod
    def _run(tab, mode):
        body = ('var TAB=%s,LMODE=%s,log=[];function sortLocal(l){return l}function localVisible(){return [1,2,3]}' % (json.dumps(tab), json.dumps(mode))
                + 'function renderWall(l){log.push("wall:"+l.length)}function renderTimeline(l){log.push("timeline")}'
                  'function renderLocalTable(l){log.push("table")}function renderProjBanner(l){log.push("banner")}'
                  'function updateMetrics(){log.push("metrics")}'
                + '\n' + _between(_script(), 'function renderLocal(){', 'function renderWall(list){')
                + '\nrenderLocal();console.log(JSON.stringify(log));')
        out = _node(body)
        if out.returncode != 0:
            raise AssertionError(out.stderr[-1500:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_drawing_the_local_library_always_refreshes_the_counts(self):
        for mode in ('grid', 'timeline', 'table'):
            with self.subTest(mode=mode):
                log = self._run('local', mode)
                self.assertEqual(log[-2:], ['banner', 'metrics'], log)
                self.assertEqual(log[0].split(':')[0], {'grid': 'wall', 'timeline': 'timeline', 'table': 'table'}[mode])

    def test_nothing_is_drawn_or_counted_on_the_camera_tab(self):
        self.assertEqual(self._run('cam', 'grid'), [])


class LibraryChangedTests(unittest.TestCase):
    """启动时后台把上次没搬完的成片补进素材库（搬一个 2GB 的要十几秒），可能比页面第一次扫描还晚：
    已经打开着的页面要自己重新扫，不然用户得刷新一次才看得到。做法是 /api/state 里带一个素材库版本号，
    轮询发现它变了就重扫。"""

    @staticmethod
    def _snippet():
        # poll() 是一整行长函数：只取「拿到状态之后、更新各种显示之前」那一段
        poll = _between(_script(), 'async function poll(){', "applyWifiGuidance();$('curwifi')")
        return poll[poll.index('if(STATE.privacy_accepted===false)'):]

    def _poll(self, states):
        body = ('var STATE,LIB_REV,scans=0;function setConsentVisible(){}function scan(){scans++}\n'
                + 'async function once(s){STATE=s;' + self._snippet() + '}\n'
                + 'var out=' + json.dumps(states) + ';\n'
                + '(async function(){var r=[];for(var i=0;i<out.length;i++){await once(out[i]);r.push(scans)}'
                  'console.log(JSON.stringify({after_each:r,lib_rev:LIB_REV}))})()'
                  '.catch(function(e){console.error(e&&e.stack||e);process.exit(3)});')
        out = _node(body)
        if out.returncode != 0:
            raise AssertionError(out.stderr[-1500:])
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_an_open_page_rescans_when_the_library_changed_in_the_background(self):
        r = self._poll([{'lib_rev': 3, 'privacy_accepted': True}, {'lib_rev': 3, 'privacy_accepted': True},
                        {'lib_rev': 4, 'privacy_accepted': True}, {'lib_rev': 4, 'privacy_accepted': True}])
        self.assertEqual(r, {'after_each': [0, 0, 1, 1], 'lib_rev': 4})     # 第一次只记下；变了才扫一次

    def test_nothing_is_scanned_before_the_privacy_policy_is_accepted(self):
        r = self._poll([{'lib_rev': 7, 'privacy_accepted': False}, {'lib_rev': 8, 'privacy_accepted': False},
                        {'lib_rev': 8, 'privacy_accepted': True}])
        self.assertEqual(r, {'after_each': [0, 0, 0], 'lib_rev': 8})         # 同意之后版本号没再变，不必补扫：首次扫描本来就在后面

    def test_the_state_endpoint_reports_the_library_version(self):
        src = open(os.path.join(REPO, 'app', 'web_app.py'), encoding='utf-8').read()
        self.assertIn("'lib_rev': ST['lib_rev'] if accepted else 0", src)   # 没同意授权时不透露


if __name__ == '__main__':
    unittest.main()
