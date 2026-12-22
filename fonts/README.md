# 随应用打包的开源字体 / Bundled fonts

剪辑工作台的文字（标题、字幕）由 Concat 引擎渲染。引擎只认两类字体：**装在系统字体目录里的**，和它自己内嵌的；
族名要一字不差。Ubuntu 基础镜像里中文只有思源黑体、思源宋体，也没有表情字体。这个目录里的字体补上这一块：
装进镜像的 `/usr/local/share/fonts/luna/`，界面里的字体下拉只列引擎真正认的字体（`app/font_catalog.py`）。

全部是 SIL Open Font License 1.1，可以随应用分发；授权原文在 `LICENSES/`（镜像里放在 `/usr/share/doc/luna-sync-fonts/`）。
字体文件保持上游原样，没有改过。

| 文件 | 字体 | 版本 / 来源 | 覆盖 | 授权 |
| --- | --- | --- | --- | --- |
| `LXGWWenKai-Regular.ttf`、`LXGWWenKai-Medium.ttf` | 霞鹜文楷（楷体） | v1.530 · https://github.com/lxgw/LxgwWenKai | 约 2.1 万常用汉字 + 扩展区，含英文数字 | OFL 1.1 |
| `SmileySans-Oblique.ttf` | 得意黑（窄斜体标题字） | v2.0.1 · https://github.com/atelier-anchor/smiley-sans | 约 8000 汉字，含英文数字 | OFL 1.1 |
| `MaShanZheng-Regular.ttf` | 马善政毛笔楷书 | https://github.com/googlefonts/mashanzheng（Google Fonts） | GB 2312 的 6763 字 | OFL 1.1 |
| `ZCOOLQingKeHuangYou-Regular.ttf` | 站酷庆科黄油体（圆黑） | https://github.com/googlefonts/zcool-qingke-huangyou | 约 9200 汉字 | OFL 1.1 |
| `ZCOOLKuaiLe-Regular.ttf` | 站酷快乐体（可爱） | https://github.com/googlefonts/zcool-kuaile | GB 2312 的 6763 字 | OFL 1.1 |
| `ZCOOLXiaoWei-Regular.ttf` | 站酷小薇体（文艺） | https://github.com/googlefonts/zcool-xiaowei | GB 2312 的 6763 字 | OFL 1.1 |
| `ZhiMangXing-Regular.ttf` | 钟齐志莽行书 | https://github.com/googlefonts/zhimangxing | GB 2312 的 6763 字 | OFL 1.1 |
| `LongCang-Regular.ttf` | 有字库龙藏体（手写） | https://github.com/googlefonts/longcang | GB 2312 的 6763 字 | OFL 1.1 |
| `NotoColorEmoji.ttf` | Noto 彩色表情 | Debian 包 `fonts-noto-color-emoji` 2.051-1 · https://github.com/googlefonts/noto-emoji | 约 1500 个表情码位（位图格式，任何渲染器都能显示成彩色） | OFL 1.1 |

## 引擎怎么挑字体

引擎的做法（Concat 0.2.9 的源码 `concat-text`，和它用的 fontdb 0.23；再在成品镜像里让引擎逐项画出来量过，
核实脚本见文末）：

- **登记顺序**：引擎启动时照 `/etc/fonts/fonts.conf` 的目录列表扫（macOS 上是 fontdb 自己定的那几个目录，见
  `font_catalog.mac_font_dirs`），一个目录里按文件系统的顺序（不排序，机器之间
  不一样），碰到子目录就地往下扫；最后登记它内嵌的字体——默认的 Hanken Grotesk、二十几个英文花字体，其它文字的兜底字体
  排在最后。没有 PostScript 名字的字体不登记。清单读目录用的是同一份顺序，所以打平的时候谁先谁后说得准。
- **族名**：先去掉首尾的引号和空格；认排版族名（name 表第 16 号，各种语言的写法都算），没有才是老族名（第 1 号）。
  别的名字一概不认，也不报错：按名字找不到 → 找「无衬线」这一类的通用字体 → 拿「最先登记的那个字面」来画，字重也不跟。
  我们带的那套 fontconfig 配置里通用字体最后落到 Arial、FreeSans 这几款，镜像里都没装，所以就是最先登记的思源黑体
  （成品镜像里实测；核实脚本每次都查这几款没被装进镜像）。所以应用在把文字样式发给引擎之前，会把对不上的名字换成
  实际有的字体。
- **停用的名字**：`Helvetica Neue`、`Synonym` 引擎曾经内嵌、后来拿掉了。填了它，引擎不找系统里同名的字体，直接用内嵌的
  Hanken Grotesk（Mac 上 0.2.8、0.2.9 实测都这样）。所以下拉里不列它们。
- **默认字体**：不写字体时，引擎把默认字体的名字存进工程。0.2.9 起是内嵌的 Hanken Grotesk（只有英文数字，汉字借思源黑体）；
  0.2.8 存的却是 `"Cabinet Grotesk"`，而它并没有这个字体，画出来是兜底的字面。镜像里带的是 0.2.9；Mac、Windows 上
  引擎是机器上自己装的，版本不受控——所以应用启动后在后台问引擎一次（起一个一次性的引擎、加一条不写字体的标题、读回来，
  约几秒），答案按引擎文件记在状态目录的 `editor/engine-default.json`，下次启动直接读。
- **主字面**：在这个族自己的字面里按 CSS 的规矩挑——先字宽，再倾斜（要斜体：斜体 → 倾斜体 → 正体；要正体反过来），
  再字重就近，打平取先登记的。字体只有一张字面时，选「粗体」也不会加粗；可变字体也只按它声明的那个字重画。
- **缺的字**：一行一行地借。组合符号跟着前一个字符走；主字面有这个字就用主字面；上一个字刚借来的字面能画就沿用
  （一行外文不拆成好几种字体）；不然在这段文字借过的字面里找；再不然现借——能自己上色的（彩色表情）排在最前，
  其余按「倾斜与否一致、字重最近」挑，打平按登记先后。
- **内嵌的字体**：程序里嵌着的并不都登记——Cantarell 嵌在里面，引擎却不认这个名字。所以清单只按名单收内嵌字体
  （`font_catalog.ENGINE_FAMILIES`，和 concat-text 源码里登记的三组一致）。

## fonts.conf：只多一行目录

`fonts.conf` 是 Ubuntu 24.04 自带的那份，只多了一行目录（原版存在 `tests/fixtures/`，有测试逐行比对）。镜像里放在
`/etc/fonts/fonts.conf`。

多的这一项 `/usr/share/fonts/luna-fallback` 排在列表最前面，里面只有**从系统思源黑体里原样取出来的简体中文字面**，
常规、粗体两张（`NotoSansCJKsc-Regular.otf`、`NotoSansCJKsc-Bold.otf`）。原因有两个：

- 花字体的字库都不全（马善政毛笔楷书、站酷几款只有 GB 2312 的 6763 字）。所选字体缺的字，引擎向「字重最接近、
  登记在先」的字面借。这一项排在最前、里面只有思源黑体，借到的就总是中性的思源黑体，而不是哪台机器碰巧先扫到的字体。
- 系统的思源黑体是一个集合文件，日文字面排在最前。只放一个指向它的链接，借到的就是日文写法——基本汉字区有
  8600 多个字和简体写法不同（「直」「真」「者」「角」「丟」「爭」……）。所以要把简体字面单独取出来。

取字面是 `python3 /app/font_catalog.py install-first`（`font_catalog.extract_face`：各张表按字节照抄，只重写文件头和
表目录，不带原文件的数字签名，重算整体校正值）。Dockerfile 构建时取一次；热补丁升级上来的镜像里没有，应用在建清单
之前、每次起引擎之前各补一次——已经取好的不动，约 0.05 秒；现取约 1.1 秒。

打包字体放在 `/usr/local/share/fonts/luna/`，在目录列表里排在系统字体后面：花字体一定排在思源黑体后面。

## 开发和测试时注意

引擎把画好的标题缓存在 `~/.local/share/app.concat.editor/titles/`，**键只有标题样式，不含字体环境**。在开发容器里
改了字体（增、删、挪、换 fonts.conf）之后光重启引擎不够：同一容器里后起的引擎遇到相同样式的标题，拿到的还是旧图。
先清掉那个目录再测；做对比实验时每个引擎各用一份 HOME。

核实脚本 `tools/font_verify.py`：让引擎把下拉里的每个字体、每种借字组合都画一遍，和清单说的逐个比。在成品镜像的
一次性容器里跑，用法见文件开头。Mac 开发机上另有一份 `tools/font_verify_mac.py`：对着机器上装的 Concat（版本不受控）
量清单里和版本、平台有关的那几条——默认字体名、不认识的名字、停用的名字、系统字体目录。

新增字体时：把 `.ttf` 放进来、附上授权文件、在 `app/font_catalog.py` 的 `ZH_LABELS` 里写中文名，再更新 `THIRD-PARTY-NOTICES.md`。
