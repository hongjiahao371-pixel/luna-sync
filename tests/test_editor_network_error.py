"""剪辑工作台的网络层失败提示与导出入库失败提示（2026-12-05）。

请求没发出去、或者连接被断开（网络中断、服务正在重启）时，fetch 自己抛错。以前这个错原样冒到界面上：
顶栏写着「剪辑引擎不可用：Failed to fetch」——把网络问题说成引擎坏了，中文界面里还夹着一句英文。

另一处：成片已经渲染完成、只是没能放进素材库（多半是空间不够）。以前界面上只有一行系统报错
（导出失败：[Errno 28] No space left on device: …），用户不知道成片还在、重启后会自动补放进「剪辑」。

这里把页面脚本里对应的函数和英文对照表抽出来放在 node 里跑。
"""
import json
import os
import re
import shutil
import subprocess
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
# LUNA_TEST_TEMPLATE：换一份模板来跑（做反向对照用）
TEMPLATE = os.environ.get('LUNA_TEST_TEMPLATE') or os.path.join(REPO, 'app', 'templates', 'index.html')

NETWORK_ZH = '连接服务失败（网络中断或服务正在重启），请稍后重试'
DELIVER_ZH = '成片已经渲染完成，但没能放进素材库（多半是空间不够）。腾出空间后重启应用，会自动补放进「剪辑」文件夹'


def _script():
    with open(TEMPLATE, encoding='utf-8') as f:
        html = f.read()
    return re.search(r'(?s)<script(?![^>]*src=)[^>]*>(.*?)</script>', html).group(1)


def _node(body):
    if shutil.which('node') is None:
        raise unittest.SkipTest('node is not installed in this environment')
    out = subprocess.run(['node', '-e', body], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError(out.stderr[-1500:])
    return json.loads(out.stdout.strip().splitlines()[-1])


def _ed_api_js():
    script = _script()
    i = script.index('async function edApi(url, opts){')
    return script[i:script.index('\n}\n', i) + 3]


def _ed_err_js():
    script = _script()
    i = script.index('function edErr(e){')
    return script[i:script.index('\n}\n', i) + 3]


def _english_js():
    script = _script()
    return (re.search(r'var ED_EN=\{[\s\S]*?\n\};\n', script).group(0)
            + re.search(r'var ED_EN_TAG=\{[\s\S]*?\n\}\n', script).group(0)
            + re.search(r'var ED_EN_RE=\[[\s\S]*?\n\];\n', script).group(0)
            + re.search(r'function edTrCore\(t,ctx\)\{[\s\S]*?\n\}\n', script).group(0)
            + re.search(r'function edTr\(s,ctx\)\{[\s\S]*?\n\}\n', script).group(0))


class NetworkErrorTests(unittest.TestCase):

    def _run(self, fetch_body):
        return _node(_ed_api_js() + _ed_err_js() + """
var fetch=function(url,opts){ %s };
(async function(){
  var out={};
  try{ await edApi('/api/editor/session',{method:'POST',body:'{}'}); out.unexpected='resolved' }
  catch(e){ out.code=e.message; out.text=edErr(e) }
  try{ await edApi('/api/editor/state'); out.get_also=e=>1 }
  catch(e){ out.get_code=e.message }
  console.log(JSON.stringify(out));
})().catch(function(e){console.error(e&&e.stack||e);process.exit(3)});
""" % fetch_body)

    def test_a_request_that_never_left_the_device_is_reported_as_a_network_problem(self):
        """Chrome 报 Failed to fetch，Firefox 报 NetworkError…，Safari 报 Load failed：都归成一个错误码 + 一句中文说明"""
        for how in ("throw new TypeError('Failed to fetch')", "throw new TypeError('NetworkError when attempting to fetch resource.')",
                    "throw new TypeError('Load failed')", "return Promise.reject(new TypeError('Failed to fetch'))"):
            with self.subTest(browser=how):
                r = self._run(how)
                self.assertEqual(r['code'], 'network_error')
                self.assertEqual(r['text'], NETWORK_ZH)
                self.assertEqual(r['get_code'], 'network_error')

    def test_server_errors_keep_their_own_message(self):
        """引擎 / 服务端返回的错误照旧原样给出来，不被误报成网络问题"""
        r = self._run("return Promise.resolve({status:500,json:function(){return Promise.resolve({ok:false,error:'concat_engine_missing'})}})")
        self.assertEqual(r['code'], 'concat_engine_missing')
        self.assertEqual(r['text'], '没找到剪辑引擎（Concat）')
        r = self._run("return Promise.resolve({status:503,json:function(){return Promise.reject(new Error('html'))}})")
        self.assertEqual(r['code'], 'bad_response')

    def test_a_successful_response_is_returned_as_is(self):
        r = _node(_ed_api_js() + """
var fetch=function(){return Promise.resolve({status:200,json:function(){return Promise.resolve({ok:true,name:'p1'})}})};
(async function(){console.log(JSON.stringify(await edApi('/api/editor/session')))})().catch(function(e){console.error(e&&e.stack||e);process.exit(3)});
""")
        self.assertEqual(r, {'ok': True, 'name': 'p1'})

    def _label(self, err):
        html = _script()
        i = html.index('function edOpenFailText(err){')
        fn = html[i:html.index('\n}\n', i) + 3]
        return _node(_ed_err_js() + fn + '\nvar ERR=' + json.dumps(err) + ';\n'
                     + '(async function(){console.log(JSON.stringify(edOpenFailText(ERR)))})()'
                       '.catch(function(e){console.error(e&&e.stack||e);process.exit(3)});\n')

    def test_the_workbench_label_tells_a_network_problem_from_an_engine_problem(self):
        """顶栏那句话走这个函数拼；工作台打不开的处理里必须用它"""
        html = _script()
        i = html.index('async function edOpenWorkbench(){')
        body = html[i:html.index('\n}\n', i)]
        self.assertIn('sv.textContent=edOpenFailText(err)', body)
        self.assertNotIn("'剪辑引擎不可用：'+", body)
        self.assertEqual(self._label({'message': 'network_error'}), '剪辑工作台没打开：' + NETWORK_ZH)
        self.assertEqual(self._label({'message': 'concat_engine_missing'}), '剪辑引擎不可用：没找到剪辑引擎（Concat）')
        self.assertEqual(self._label({'message': 'no_session'}), '剪辑引擎不可用：剪辑会话没打开，请刷新页面')


class EnglishTests(unittest.TestCase):

    def _tr(self, items):
        return _node("const LANG='en';\n" + _english_js()
                     + '\nconst L=' + json.dumps(items, ensure_ascii=False)
                     + ';console.log(JSON.stringify(L.map(function(s){return [s,edTr(s)]})));')

    def test_the_new_messages_have_english(self):
        items = [NETWORK_ZH, DELIVER_ZH, '剪辑工作台没打开：' + NETWORK_ZH, '剪辑引擎不可用：没找到剪辑引擎（Concat）',
                 '剪辑引擎不可用：剪辑会话没打开，请刷新页面']
        got = {}
        for src, en in self._tr(items):
            with self.subTest(src=src):
                self.assertIsNotNone(en, '英文对照表里没有这句：%s' % src)
                self.assertNotRegex(en, r'[\u4e00-\u9fff]', '英文句子里还夹着中文：%s' % en)
                self.assertNotEqual(en, src)
                got[src] = en
        self.assertTrue(got['剪辑工作台没打开：' + NETWORK_ZH].startswith('Edit Studio could not be opened: Could not reach the service'))
        self.assertEqual(got['剪辑引擎不可用：没找到剪辑引擎（Concat）'], 'Edit engine unavailable: The Concat engine was not found')
        self.assertEqual(got['剪辑引擎不可用：剪辑会话没打开，请刷新页面'], 'Edit engine unavailable: No edit session is open; please refresh the page')
        self.assertIn('restart the app', got[DELIVER_ZH])

    def test_text_carried_along_inside_a_sentence_is_not_rewritten_by_patterns(self):
        """句子带出来的那一段只按整句对照换英文：文件名这类用户数据（成片在「剪辑/…」里，文件夹名是中文）不能被模式改写"""
        r = self._tr(['✓ 成片已生成：剪辑/剪辑-20261129-175841.mp4', '导出失败：剪辑-20261129-175841.mp4'])
        got = dict(r)
        self.assertTrue(got['✓ 成片已生成：剪辑/剪辑-20261129-175841.mp4'].startswith('✓ Export ready: '))
        self.assertIn('剪辑/剪辑-20261129-175841.mp4', got['✓ 成片已生成：剪辑/剪辑-20261129-175841.mp4'])
        self.assertTrue(got['导出失败：剪辑-20261129-175841.mp4'].startswith('Export failed: '))
        self.assertTrue(got['导出失败：剪辑-20261129-175841.mp4'].endswith('剪辑-20261129-175841.mp4'))

    def test_the_export_error_code_is_shown_with_the_new_message(self):
        html = _script()
        self.assertIn("export_deliver_failed:'" + DELIVER_ZH + "'}[st.error]", html)


if __name__ == '__main__':
    unittest.main()
