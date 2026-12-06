"""剪辑工作台的命令队列与效果链移除（2026-12-05）。

套用 / 移除效果都是「读界面上的状态 → 算出整条效果链 → 整条发回引擎」。两条命令同时在路上时，
后发的按旧状态算出来的链会把先发的盖掉：连点两个滤镜只剩最后一个，连点两个移除剩一个没移掉。
本机不加任何延迟就能复现，NAS 上（命令往返更慢）更容易碰到。

修法两件事，这里分别验：
- 编辑命令在浏览器里排成一队，上一条回来、新状态落到界面之后，下一条才开始读状态；
- 移除时按「点的是哪一件」的内容去找，不按界面上的下标（排队期间效果链可能已经被改过）。
"""
import os
import re
import subprocess
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用：拿去掉排队的版本跑，测试必须失败）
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


def _node(body):
    if subprocess.run(['which', 'node'], capture_output=True).returncode != 0:
        raise unittest.SkipTest('node is not installed in this environment')
    return subprocess.run(['node', '-e', body], capture_output=True, text=True, timeout=60)


QUEUE_JS = None
CHAIN_JS = None


def _queue_js():
    global QUEUE_JS
    if QUEUE_JS is None:
        QUEUE_JS = _between(_script(), 'var ED_Q=Promise.resolve()', 'function edRenderTop()')
    return QUEUE_JS


def _chain_js():
    global CHAIN_JS
    if CHAIN_JS is None:
        CHAIN_JS = _between(_script(), 'var ED_FX_LIST=[]', 'function edRenderFxChain(')
    return CHAIN_JS


# 队列那一段源码依赖的外部东西：状态标签、发请求、把新状态画到界面。测试里都换成最简单的替身
STUBS = r"""
var ED_OPENING=false,ED_SEL=null;
var label={textContent:'已保存',className:'cc-saved'};
function $(id){return id==='edSaved'?label:null}
var server=[],client=[],calls=[],log=[];
function edApi(url,opts){
  // 引擎：按到达顺序处理，每条 30 毫秒；响应里带处理完的状态
  var cmd=JSON.parse(opts.body);
  return new Promise(function(res){setTimeout(function(){server=cmd.patch.list.slice();log.push(cmd.patch.list.join(''));res({list:server.slice()})},30)});
}
function edSetState(d){client=d.list.slice()}
function uiToast(m){log.push('toast:'+m)}
function edErr(e){return String(e&&e.message||e)}
var toasts=[];
"""


class CommandQueueTests(unittest.TestCase):

    def test_two_quick_read_modify_write_commands_both_take_effect(self):
        """连点两个滤镜：两条命令都按界面上的状态算整条链，结果两个都得在"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var add=function(name){return edRun(function(){
    var chain=client.slice();chain.push(name);          // 读界面上的状态
    return edCmd({patch:{list:chain}});                 // 整条发回去
  })};
  var p1=add('adjust'),p2=add('bronze');                // 第一条还没回来就发第二条
  await Promise.all([p1,p2]);
  console.log(JSON.stringify({server:server,client:client}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual(d['server'], ['adjust', 'bronze'])
        self.assertEqual(d['client'], ['adjust', 'bronze'])

    def test_a_command_is_sent_only_after_the_previous_state_is_on_screen(self):
        """下一条命令开始读状态时，界面上的状态必须已经包含上一条的结果"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var seen=[];
  var job=function(name){return edRun(function(){seen.push([name,client.join(',')]);return edCmd({patch:{list:client.slice().concat([name])}})})};
  await Promise.all([job('a'),job('b'),job('c')]);
  console.log(JSON.stringify(seen));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        self.assertEqual(json.loads(out.stdout), [['a', ''], ['b', 'a'], ['c', 'a,b']])

    def test_failed_command_does_not_block_the_queue(self):
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var r1=await edRun(function(){throw new Error('engine said no')});
  var r2=await edRun(function(){return edCmd({patch:{list:['ok']}})});
  await ED_Q;
  console.log(JSON.stringify({r1:r1,r2:r2,label:label.textContent,cls:label.className,client:client,log:log}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual([d['r1'], d['r2']], [False, True])
        self.assertEqual(d['client'], ['ok'])
        self.assertEqual(d['label'], '已保存')

    def test_failed_command_marks_unsaved(self):
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  await edRun(function(){return Promise.reject(new Error('boom'))});
  console.log(JSON.stringify({label:label.textContent,cls:label.className,log:log}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual((d['label'], d['cls']), ('未保存', 'cc-saved err'))
        self.assertTrue(any(x.startswith('toast:') and 'boom' in x for x in d['log']), d['log'])

    def test_command_inside_a_running_action_is_not_queued_again(self):
        """edRun 里的操作会调 edCmd：这时直接发，否则它会等自己，永远不结束"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var done=false;
  var p=edRun(async function(){
    await edCmd({patch:{list:['x']}});
    await edCmd({patch:{list:['x','y']}});
    done=true;
  });
  var winner=await Promise.race([p.then(function(){return 'action'}),new Promise(function(r){setTimeout(function(){r('timeout')},4000)})]);
  console.log(JSON.stringify({winner:winner,done:done,client:client}));
  process.exit(0);
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual(d['winner'], 'action')
        self.assertTrue(d['done'])
        self.assertEqual(d['client'], ['x', 'y'])

    def test_slow_commands_show_working_in_the_top_bar(self):
        """命令超过 0.4 秒没回来：顶栏「已保存」换成「处理中…」；都回来后恢复"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var sleep=function(ms){return new Promise(function(r){setTimeout(r,ms)})};
  var seen=[];
  var p=edRun(function(){return edCmd({patch:{list:['slow']}}).then(function(){return sleep(900)})});
  await sleep(150);seen.push(label.textContent);      // 还没到 0.4 秒：不闪
  await sleep(450);seen.push(label.textContent);      // 0.6 秒：命令还在路上
  await p;
  seen.push(label.textContent);
  console.log(JSON.stringify({seen:seen,cls:label.className}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual(d['seen'], ['已保存', '处理中…', '已保存'])
        self.assertEqual(d['cls'], 'cc-saved')

    def test_fast_commands_do_not_flicker_the_label(self):
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var seen=[],orig=label.textContent,prop=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(label),'textContent');
  Object.defineProperty(label,'textContent',{get:function(){return this._t||''},set:function(v){seen.push(v);this._t=v}});
  label.textContent=orig;
  await edRun(function(){return edCmd({patch:{list:['fast']}})});
  await new Promise(function(r){setTimeout(r,500)});
  console.log(JSON.stringify({seen:seen,now:label.textContent,cls:label.className}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertNotIn('处理中…', d['seen'])
        self.assertEqual((d['now'], d['cls']), ('已保存', 'cc-saved'))

    def test_commands_are_held_while_another_project_is_being_opened(self):
        """切换工程期间新发的命令先挡住，工程打开之后才发出去"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  var order=[];
  await ED_Q;var release=edHoldCommands();
  order.push('open-start');
  var p=edRun(function(){order.push('sent');return edCmd({patch:{list:['after-open']}})});
  await new Promise(function(r){setTimeout(r,120)});
  order.push(label.textContent);          // 还没轮到它
  release();order.push('open-end');
  await p;
  console.log(JSON.stringify({order:order,client:client}));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        d = json.loads(out.stdout)
        self.assertEqual(d['order'], ['open-start', '已保存', 'open-end', 'sent'])
        self.assertEqual(d['client'], ['after-open'])

    def test_hold_is_released_when_the_queue_is_idle(self):
        """放行函数在队列空着的时候也能用（打开工程失败时 finally 里会调）"""
        out = _node(STUBS + _queue_js() + r"""
(async function(){
  await ED_Q;var release=edHoldCommands();release();
  await edRun(function(){return edCmd({patch:{list:['x']}})});
  console.log(JSON.stringify(client));
})().catch(function(e){console.error(e);process.exit(2)});
""")
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        self.assertEqual(json.loads(out.stdout), ['x'])


class EffectChainLookupTests(unittest.TestCase):

    def _run(self, body):
        out = _node('var ED_FX_LIST=[];\n' + _chain_js() + '\n' + body)
        self.assertEqual(out.returncode, 0, out.stderr)
        import json
        return json.loads(out.stdout)

    def test_finds_the_clicked_effect_by_content(self):
        d = self._run(r"""
var chain=[{id:'adjust',enabled:true,params:{contrast:30,tone:80}},{id:'lofi',enabled:true,params:{bits:8}}];
// 用户点的是界面上第 2 件（lofi）；排队期间第 1 件已经被前面的命令改过参数
var clicked={slot:'videoEffects',i:1,f:{id:'lofi',enabled:true,params:{bits:8}}};
console.log(JSON.stringify({now:edChainFind(chain,clicked),stale:edChainFind([{id:'adjust',enabled:true,params:{contrast:55,tone:80}},{id:'lofi',enabled:true,params:{bits:8}}],{slot:'videoEffects',i:0,f:{id:'adjust',enabled:true,params:{contrast:30,tone:80}}})}));
""")
        self.assertEqual(d, {'now': 1, 'stale': 0})

    def test_two_of_the_same_kind_are_told_apart(self):
        d = self._run(r"""
var chain=[{id:'adjust',params:{contrast:10}},{id:'adjust',params:{contrast:90}},{id:'lofi',params:{}}];
var second={slot:'videoEffects',i:1,f:{id:'adjust',params:{contrast:90}}};
var i=edChainFind(chain,second);chain.splice(i,1);
console.log(JSON.stringify(chain));
""")
        self.assertEqual(d, [{'id': 'adjust', 'params': {'contrast': 10}}, {'id': 'lofi', 'params': {}}])

    def test_key_order_and_defaults_do_not_hide_a_match(self):
        """引擎回传的参数键顺序、补上的默认值可能和点的时候不一样：先按内容找，找不到再按种类找"""
        d = self._run(r"""
var clicked={slot:'videoEffects',i:0,f:{id:'lofi',enabled:true,params:{bits:8,strength:1}}};
var chain=[{id:'adjust',params:{}},{id:'lofi',enabled:true,params:{strength:1,bits:8,extra:0}}];
console.log(JSON.stringify(edChainFind(chain,clicked)));
""")
        self.assertEqual(d, 1)

    def test_already_removed_is_a_no_op(self):
        d = self._run(r"""
console.log(JSON.stringify([
  edChainFind([{id:'lofi',params:{bits:8}}],{slot:'videoEffects',i:0,f:{id:'adjust',params:{}}}),
  edChainFind([],{slot:'videoEffects',i:0,f:{id:'adjust',params:{}}}),
  edChainFind([{id:'lofi',params:{}}],null),
  edChainFind([{id:'lofi',params:{}}],{slot:'videoEffects',i:0,f:null}),
  edChainFind([{id:'lofi',params:{}}],{slot:'videoEffects',i:3,f:null})
]));
""")
        self.assertEqual(d, [-1, -1, -1, 0, -1])

    def test_signature_ignores_key_order_only(self):
        d = self._run(r"""
console.log(JSON.stringify([
  edFxSig({id:'a',params:{x:1,y:2}})===edFxSig({id:'a',params:{y:2,x:1}}),
  edFxSig({id:'a',params:{x:1}})===edFxSig({id:'a',params:{x:2}}),
  edFxSig({id:'a',enabled:false,params:{}})===edFxSig({id:'a',enabled:true,params:{}})
]));
""")
        self.assertEqual(d, [True, False, False])


class QueueWiringTests(unittest.TestCase):
    """队列、按内容移除、变灰标记都得接进模板里，别只是定义了没用上"""

    def setUp(self):
        self.script = _script()
        with open(TEMPLATE, encoding='utf-8') as f:
            self.html = f.read()

    def test_every_editor_action_runs_through_the_queue(self):
        self.assertRegex(self.script, r'function edRun\(fn, okMsg\)\{\s*return edQueue\(fn\)')
        self.assertRegex(self.script, r'if\(!ED_INJOB\)return edQueue\(function\(\)\{return edCmd\(command\)\}\)')
        self.assertEqual(self.script.count('edQueue('), 3, 'edQueue 只该在 edCmd 和 edRun 里用')

    def test_removing_an_effect_does_not_use_the_on_screen_index(self):
        click = _between(self.script, "chain.addEventListener('click'", "chain.addEventListener('change'")
        self.assertIn('edChainFind(arr,it)', click)
        self.assertIn('if(k<0)return null', click)
        self.assertNotRegex(click, r'splice\(i,')

    def test_removing_marks_the_item_pending_until_the_command_is_done(self):
        click = _between(self.script, "chain.addEventListener('click'", "chain.addEventListener('change'")
        self.assertIn("item.classList.add('pending')", click)
        self.assertIn(".then(function(){edPendingRelease(sig)})", click)
        self.assertIn('.fxchain-item.pending{opacity:.45;pointer-events:none}', self.html)
        self.assertRegex(self.script, r"ED_FX_PENDING\[edFxSig\(it\.f\)\]\?' pending':''")

    def test_project_switches_wait_for_the_queue_and_hold_new_commands(self):
        self.assertEqual(self.script.count('await ED_Q;release=edHoldCommands();'), 3, '新建 / 打开 / 删除项目都要等队列清空')
        self.assertEqual(self.script.count('if(release)release()'), 3, '三个入口的 finally 里都要放行')
        self.assertRegex(self.script, r'if\(ok\|\|ED_BUSY\)edBusy\(false\)')

    def test_working_label_has_english(self):
        self.assertIn("'处理中…':'Working…'", self.script)
        self.assertIn('.cc-saved.busy{', self.html)
        # 队列没清空时不碰状态标签（否则每条命令回来都会把它改回「已保存」）
        self.assertRegex(self.script, r"if\(!ED_QN\)\{var sv=\$\('edSaved'\);sv\.textContent='已保存'")


if __name__ == '__main__':
    unittest.main()
