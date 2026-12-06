"""英文界面下，日志面板里的服务端文案靠前端 logText() 翻译。

2026-11-29 清点：82 处 addlog 里固定格式的文案有一多半没翻译（启动、登录、同意授权那几行每次都会出现），
另有 8 条旧规则因为写在「全角逗号换成半角」之后而永远匹配不上。这里用真实格式的样例把整张表钉住：
样例里的用户数据（文件名、文件夹名）一律用英文，所以英文输出里只要还有汉字，就是界面文案没翻译。
"""
import json
import os
import re
import shutil
import subprocess
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


class LogTranslationTests(unittest.TestCase):

    SAMPLES = [
        'TLS 证书生成失败，已回退明文 HTTP；建议安装 python3-cryptography 或配置 LUNA_TLS_CERT/LUNA_TLS_KEY',
        'TLS 证书加载失败(/state/tls/c.pem): boom，已回退明文 HTTP',
        'WiFi 后端更新: wpa_supplicant，无线网卡: wlan0',
        'WiFi 后端更新: none，无线网卡: 未检测到',
        '已配置相机网段地址 192.168.42.2/24',
        '配置相机网段地址失败: RTNETLINK answers: File exists',
        '商店版不保存 WiFi（应用内不收集 Wi-Fi 信息）',
        '未保存 WiFi: 密码为空',
        '已记住 WiFi: Luna Ultra 1234',
        '当前为手动连接模式，不管理 WiFi',
        '未检测到无线网卡',
        '连接 Luna Ultra 1234 ...',
        '未扫到 Luna Ultra 1234',
        '本轮未扫到 Luna Ultra 1234，继续尝试连接',
        '连接失败: 密码错误',
        '已连 Luna Ultra 1234',
        '连接 Luna Ultra 1234 失败: timeout',
        '相机连接空闲超时，已断开（下次同步自动重连）',
        '列文件失败:timeout',
        '自动同步已在运行',
        '自动同步队列执行中，本轮无需重复扫描',
        '自动同步未开始: 相机未就绪',
        '检测到 Luna 有响应，重试自动同步检查',
        '自动同步未开始: 扫描相机文件失败',
        '自动同步跳过 2 个 LRV 文件',
        '自动同步加入 3 个新文件',
        '自动同步检查完成，没有新文件',
        'IMG_1.jpg 不在列表',
        '自动同步已停止 VID_1.mp4',
        '已取消 VID_1.mp4',
        '准备下载失败 VID_1.mp4:timeout',
        '开始下载 VID_1.mp4',
        '完成 VID_1.mp4',
        '失败 VID_1.mp4:timeout',
        '转码完成 VID_1.mp4',
        '已同意隐私政策与用户协议',
        '用户已撤回隐私授权，应用数据已清除（素材目录未动）',
        'Web 登录失败：密码错误',
        'Web 登录成功',
        'Web 访问密码已设置',
        '自动同步已关闭',
        '自动同步已关闭: a.mp4，b.mp4',
        '自动同步已开启',
        '自动同步 LRV 已开启',
        '自动同步 LRV 已关闭',
        '自动同步等待记住 Luna WiFi',
        '自动同步等待手动连接 Luna WiFi',
        '自动同步需要先记住 Luna WiFi 密码',
        '自动同步已开启，开始检查',
        '检测到 Luna 已连接，开始自动同步检查',
        'Luna WiFi 已连接，开始自动同步检查',
        '已清除记住的WiFi',
        '加载记住的WiFi: Luna Ultra 1234',
        '加载配置中的WiFi: Luna Ultra 1234',
        '导出入选 5 个文件到 Picks',
        '自动选片完成：分析 100 张，推荐 20 张',
        '自动选片推荐已应用为入选 20 个',
        '新建项目「Trip」（12 个文件）',
        '项目按位置归入：加入 7 个文件',
        '朋友圈导出 9 张（长边 1080px）',
        '导出 XMP 标记 4 个',
        '浏览器下载导出 4 个',
        '下载 XMP 标记 4 个',
        '生成拼图 collage-1.jpg（4 张，2x2）',
        '创建精选分享页（8 张，口令 开）',
        '创建精选分享页（8 张，口令 关）',
        '重复清理：移入回收站 3 个',
        '每日精选 开启，时间 08:00',
        '每日精选 关闭',
        '每日精选：今日无推荐',
        '每日精选 2026-11-29：已复制 6 张推荐到 今日精选/2026-11-29',
        '自动剪辑完成：auto.mp4（5 段）',
        '视频拼接完成（Concat 引擎）：out.mp4，4 段',
        '视频拼接完成（FFmpeg）：out.mp4，4 段',
        '预览代理已生成：VID_1.mp4',
        'AI 抠像模型已就绪（rvm-mobilenetv3，RobustVideoMatting / GPL-3.0）',
        '剪辑工作台导出：edit-20261129-175841.mp4',
        '上次导出完成但没搬进「剪辑」的成片已补上：edit-20261115-173700.mp4',
        '之前没搬进「剪辑」的成片素材库里已经有了（Edit-20261114-161905.mp4，内容相同），没有重复放',
        '已清理上次没导完的半截文件 2 个',
        '已清理上次没渲染完的成片临时文件 1 个',
        'AI 字幕：VID_1.mp4，5 条',
        '队列 +5',
        '取消下载: a.mp4，b.mp4',
        '回收站清理 IMG_1.jpg',
        '已移入回收站 IMG_1.jpg',
        '从回收站恢复 3 个文件',
        '请求取消',
        '删除 IMG_1.jpg',
        '清理缓存 12 个文件 / 1.2 GB',
        'Luna Sync 启动；相机 Wi-Fi 请在系统的 Wi-Fi 设置里连接',
        'Luna Sync 启动，WiFi 后端: none，无线网卡: 未检测到',
        '素材保存目录: /downloads',
        '容器网关转发监听失败 172.24.0.1:8766: [Errno 98] Address already in use',
        'Web 服务仅监听本机回环，容器网关转发入口: 172.24.0.1:8766',
        '未找到可用的 docker 桥接网关地址，Web 服务回退监听所有网卡',
        'HTTPS 已启用，请使用 https:// 地址访问 Web 界面（自签证书首次打开会有告警，属正常现象）',
        '警告：当前以明文 HTTP 提供服务，登录密码与 Wi-Fi 凭据将未加密传输；生产环境请保持 TLS 开启（LUNA_TLS=auto）',
    ]

    def _translate(self):
        if shutil.which('node') is None:
            self.skipTest('node is not installed in this environment')
        with open(os.path.join(REPO, 'app', 'templates', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        fn = re.search(r'function logText\(s\)\{[\s\S]*?\n\}', html).group(0)
        script = ("const LANG='en';\n" + fn + '\nconst samples=' + json.dumps(self.SAMPLES, ensure_ascii=False)
                  + ';console.log(JSON.stringify(samples.map(logText)));')
        out = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_no_chinese_left_in_the_english_log(self):
        left = [(s, t) for s, t in zip(self.SAMPLES, self._translate()) if re.search(r'[\u4e00-\u9fff]', t)]
        self.assertEqual(left, [])

    def test_translation_actually_changes_the_text(self):
        self.assertTrue(all(t != s for s, t in zip(self.SAMPLES, self._translate())))

    def test_every_fixed_format_log_line_has_a_sample(self):
        """web_app.py 里每个以中文字面量开头的 addlog 都要有样例——新加了日志却没配翻译，这里先报出来。"""
        with open(os.path.join(REPO, 'app', 'web_app.py'), encoding='utf-8') as f:
            src = f.read()
        prefixes = set()
        for m in re.finditer(r"addlog\(\s*(['\"])", src):
            j, depth, quote = m.end() - 1, 1, None
            while j < len(src) and depth:
                c = src[j]
                if quote:
                    if c == '\\':
                        j += 2
                        continue
                    if c == quote:
                        quote = None
                elif c in '\'"':
                    quote = c
                elif c == '(':
                    depth += 1
                elif c == ')':
                    depth -= 1
                j += 1
            lit = re.match(r"(['\"])(.*?)\1", src[m.end() - 1:j - 1], re.S)
            text = lit.group(2) if lit else ''
            if not re.search(r'[\u4e00-\u9fff]', text):
                continue
            prefixes.add(re.split(r'%[sd]', text)[0].rstrip())
        uncovered = sorted(p for p in prefixes if not any(s == p or s.startswith(p) for s in self.SAMPLES))
        self.assertEqual(uncovered, [])


if __name__ == '__main__':
    unittest.main()
