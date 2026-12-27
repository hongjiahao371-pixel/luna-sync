## v1.2.0 (build 71) · 剪辑工作台 / Edit Studio

zh-CN:

1. 新增「剪辑工作台」：从同步素材库勾选素材直接排上多轨时间轴，支持拖拽重排（拖到开头或末尾自动贴合）、分割、掐头去尾、涟漪删除与变速、定格、画中画、分离音轨，以及撤销/重做和常用快捷键
2. AI 自动字幕：本地语音识别把片段里的话转成字幕并自动断句排到时间轴上（离线模型已内置，开箱即用；可选模型规格与语言）
3. AI 人像抠像与画面稳定：抠像去掉人物背后的背景（模型已内置；在导出的成片中生效，预览里不显示）；画面稳定消除手持抖动
4. 关键帧动画：缩放、位置、旋转、不透明度、音量
5. 内置 128 种特效、转场、滤镜与音频效果，可叠加，并逐个调节参数或移除
6. 文字标题排版：字体、字号、字重、颜色、描边、阴影、底色、对齐
7. 多项目管理：剪辑工程保存在 NAS 上，重启后自动恢复上次工程；切换工程时显示「正在打开…」并暂时停用工程下拉，避免打开较慢时看起来像没反应
8. 导出可选分辨率（480p–4K）与画质，成片输出到素材目录的「剪辑」文件夹
9. 4K 素材预览加速：后台生成低分辨率预览代理，拖动时间轴更流畅；代理生成期间先用缩略图垫图。导出始终使用原片
10. 视频拼接台改由开源剪辑引擎 Concat 离线渲染，拼接与掐头去尾更精确
11. 新增「工具 ▸ AI 设置」：AI 搜索用的两个服务地址可以直接在界面里填写（可选功能，默认关闭，地址需自行填写）
12. 剪辑工作台与日志面板支持中英文界面，跟随右上角的语言切换
13. 「更多 ▾」菜单新增「回收站」入口：删除到回收站的文件可在应用内恢复（保留 7 天），也可彻底删除或清空
14. 修复：部分提示框标题显示为内部键名（tagTitle / asDone / exportZipped）、清空回收站的确认框在中文界面显示英文的问题
15. 修复：快速连点两个「套用」或两个「移除」时，后一下会把前一下盖掉（连点两个滤镜，片段上只剩最后一个）。编辑操作现在按顺序执行；命令较慢时，效果链里对应的条目会先变灰，顶栏显示「处理中…」
16. 修复：相机拍的 4K 素材，时间轴上的画面缩略条和素材库的悬停预览长时间出不来，生成时还占满处理器。现在只读取关键帧，几秒内完成；某一条生成出错也不会影响后面的素材
17. 修复：自动剪辑分析较长的 4K 素材太慢，超过十分钟的素材会被整段跳过。长素材现在只取关键帧来分析，快上百倍
18. 修复：保存过的相册项目在刷新页面或换一台设备打开后不出现在相册下拉里（数据没有丢，只是没有加载）。另外相机没连着时，打开页面头一两秒本地素材库是空的；现在本地素材和相册项目先显示，不用等相机
19. 英文界面下导出的成片文件名改为 `Edit-日期-时间.mp4`（自动剪辑为 `Auto-Edit-…`）；中文界面不变
20. 修复：导出中途应用被停掉（升级、重启）后，没导完的半截文件一直留在系统里占空间（一次实测 2GB 多）。现在启动时自动清掉；如果当时成片其实已经导出完成、只是没来得及放进「剪辑」文件夹，会自动补放进去（素材库里已经有同一部时不会重复放）
21. 修复：自动剪辑、视频拼接渲染到一半出错或应用被停掉时，素材库里会留下一个打不开的半截成片。现在先写成临时文件、完成了才改成正式文件；剪辑工作台的成片如果已经导出完成但没能放进素材库（例如空间不够），下次启动会自动补放进去
22. 修复：剪辑工作台打不开时，如果是网络中断或服务正在重启，界面显示「剪辑引擎不可用：Failed to fetch」，容易误以为引擎坏了；现在会说明是连接服务失败，并提示稍后重试。英文界面下，部分提示冒号后面的原因仍是中文的问题也一并修复
23. 修复：升级或重启后，第一次打开包含较长素材的工程要等 50 多秒，期间所有剪辑操作都在排队。原因是检查预览代理是否可用时把长素材整段解码了一遍；现在不论素材多长，两秒内完成
24. 修复：窗口较宽（1920 像素）时「更多 ▾」菜单伸出面板被裁掉一半，「回收站」等入口点不到；现在菜单会自动挪到面板里面。另外剪辑工作台导出、自动剪辑、视频拼接完成后，本地素材库会自己刷新，新成片马上出现在列表里
25. 修复：「重复清理」面板里，每张缩略图下面的文件名和「保留 / 重复」标记被裁掉看不到；现在都显示出来，并加上所在文件夹（鼠标悬停可看完整路径），同名的副本也能分清
26. 修复：开着自动同步时，如果相机网络是通的但读取文件列表失败（相机出错、或相机地址被别的设备占用），日志面板每 12 秒就被同样三行提示刷屏、相机状态灯不停闪烁。现在失败后会逐步拉长重试间隔（30 秒到 10 分钟），同样的失败之后最多 30 分钟提醒一次；手动扫描照常每次都记
27. 修复：窗口不够宽时顶栏放不下（英文界面约 1390 像素宽以下、中文约 1040 以下），状态标签互相重叠，更窄时整页被撑宽、右侧被切掉——现在按钮组自动换到第二行；「添加照片到项目」里的卡片在窗口较矮或较窄时被压扁、文件名被挤掉——现在保持完整高度，放不下可以滚动；「工具 ▾」菜单在较矮的窗口里底部被面板裁掉——现在收在面板里，菜单项多时在菜单内滚动；手机宽度的英文界面里，首次使用的授权面板上「Agree and continue」按钮的文字折成两行、第二行被裁掉——现在两个按钮放不下一行时各占一行；窗口较矮时（1366×768 的笔记本），媒体库里选中一个已保存的项目后，素材网格被上面的工具栏挤得几乎看不见（英文界面下完全没有）——现在网格至少保留一整排卡片的高度，放不下时整个内容区可以上下滚动
28. 修复：剪辑工作台里选了字体，有些字却没有用上（加了花字，部分文字还是原来的样子）。原因是剪辑引擎只认这台 NAS 上装着的字体，名字对不上时不报错、直接换别的字体来画。现在字体改成下拉选择，只列真正能用的字体（新增楷体、得意黑、马善政毛笔楷书、站酷系列等 9 款开源中文字体和彩色表情）；选完立刻显示样张，所选字体里没有的字会列出来并说明由哪个字体补上；老工程里存着的「楷体」「微软雅黑」这类名字，打开时自动换成可用字体。花字体里没有的字，以前补的是日文写法的字形（「直」「真」「者」「角」等几千个字和简体写法不同），现在补的是简体中文字形。任何字体都画不了的生僻字，提示会如实说明「会显示成方框或空白」；用「默认」字体加的标题，再点选时显示成「默认」（以前显示成「Hanken Grotesk（英文）」并挂着一条提示）
29. 修复：窗口较矮时剪辑工作台排不下：1366×768 这一类窗口里排版面板放不下，「颜色」「描边」等设置被「应用排版」按钮挡住——现在整块放得下（「斜体」并到字体一行、相关设置并成一行）；再矮一些（带书签栏，或页面放大到 110% 以上）时间轴会盖住预览底下的播放按钮（⏮ ◀ ▶），点不到——现在预览区保留最小高度，整个工作台放不下时可以在工作区里上下滚动；面板没滚到底时按钮上方有阴影提示
30. 修复：窗口较窄（980 像素以下，含手机）时，剪辑工作台的属性面板浮在预览上，打开后把它自己的开关盖住了、关不掉，页面一滚还会跟着滚走；现在面板固定在屏幕右侧（顶栏下方），不再跟着页面滚动，右上角有关闭按钮，面板里的内容滚动时它也一直留着。手机宽度下空轨道的提示文字不再被裁掉，英文界面里素材卡上的「Imported」角标也不再被裁掉
31. 修复：首次使用时，点「同意并继续」之后登录表单会先显示成「登录」、随即才变成「设置访问密码」（机器较慢或远程访问时看得更明显）。现在表单一出来就是对的那一种；设置密码页切换语言后，顶部的提示语也不会再变成普通副标题
32. 修复：音轨比画面稍长的素材（长出小半帧以上，例如 30fps 下约 17 毫秒起），导出的成片在它和下一段之间会闪一帧黑，排在最后时成片末尾多出黑帧。现在这类素材加入时间轴时把时长收到最后一个画得出来的画面，不再出黑帧（最多收掉不到两帧的音轨尾巴；音轨长得多的素材保持原样）

en-US:

1. New Edit Studio: library media on a multi-track timeline — reorder, split, trim, ripple delete and speed, picture-in-picture, detach audio, undo/redo, shortcuts
2. AI auto-captions: on-device speech recognition turns speech into timeline captions (offline model bundled; size/language selectable)
3. AI cut-out and stabilization: removes the background behind a person (model bundled; export only, not the preview) and camera shake
4. Keyframes for scale, position, rotation, opacity and volume
5. 128 built-in effects, transitions, filters and audio effects — stackable, each adjustable or removable
6. Text titles: font, size, weight, color, stroke, shadow, background, alignment
7. Multiple projects: stored on the NAS, the last one restored after a restart; switching shows "Opening…" so a slow open doesn't look stuck
8. Export at 480p–4K with a quality setting; saved to the "剪辑" (Edits) folder in the media folder
9. Faster 4K preview: low-res proxies are made in the background (thumbnails meanwhile); exports use originals
10. Video joining now renders offline with the open-source Concat engine: more precise joins and trims
11. New Tools ▸ AI settings: enter the two service addresses AI search uses (optional, off by default)
12. The Edit Studio and log panel come in English too, following the top-bar language switch
13. New Trash entry in the More menu: restore trashed files (kept 7 days), delete them for good, or empty it
14. Fixes: some dialog titles showed internal key names (tagTitle/asDone/exportZipped); the empty-trash confirmation was English in the Chinese UI
15. Fix: applying or removing two effects in quick succession could undo the first; edits now run in order, pending ones dimmed
16. Fix: 4K filmstrip thumbnails took very long and maxed out the processor; only keyframes are read now (seconds); a failing clip no longer affects others
17. Fix: auto-cut analysis skipped 4K clips over ten minutes as too slow; they are now analyzed from keyframes, about a hundred times faster
18. Fix: saved photo projects were missing from the album list after a reload or on another device; with no camera connected, local files and projects show at once
19. In English, exports are named `Edit-<date>-<time>.mp4` (`Auto-Edit-…` for auto-cut); Chinese UI unchanged
20. Fix: exports interrupted by an upgrade or restart left files behind; cleaned up at startup; a finished one left outside the Edits folder is moved in
21. Fix: an auto-cut, join or Edit Studio export cut short by an error left a broken video; results are written to a temporary file first
22. Fix: offline or during a service restart the Edit Studio said "engine unavailable: Failed to fetch"; it now says the service was not reached (some English reasons were Chinese)
23. Fix: after an upgrade or restart, first opening a project with longer clips took 50+ seconds (proxy checks decoded whole clips); now under 2 s
24. Fix: at 1920 px wide the "More ▾" menu stuck out of the panel, cut in half; it now stays inside. The library also refreshes after exports, auto-cuts and joins
25. Fix: in Duplicate cleanup, file names and Keep/Duplicate labels under thumbnails were cut off; they now show with the folder, telling same-named copies apart
26. Fix: with auto sync on, a camera that answered but could not list files flooded the log every 12 s; retries now back off (30 s to 10 min) and recur at most every 30 min
27. Fixes for narrow or short windows: the top bar wraps instead of overlapping; Add-photos cards are not squashed; a tall Tools menu stays inside the panel; phone-width English buttons are not cut off; on short windows the media grid keeps a full row and scrolls
28. Fix: in the Edit Studio a chosen font was not applied to some characters — it only knows installed fonts and silently used another. Font is now a drop-down of fonts that really work (9 open-source Chinese fonts and emoji added) with a preview; missing characters are listed with their fallback (Simplified Chinese, not Japanese-style); undrawable characters are reported (empty boxes); default-font titles show as Default; old names like KaiTi are mapped
29. Fix: the Edit Studio did not fit on short windows: at 1366×768 the Typography panel hid Color/Stroke behind Apply (now fits); on shorter windows the timeline covered the play buttons under the preview — the preview keeps a minimum height and the workbench scrolls
30. Fix: under 980 px wide (phones too) the properties panel covered its own toggle, could not be closed and scrolled off the page; it's now pinned to the screen with a close button; the phone-width empty-track hint and Imported badge are not cut off
31. Fix: on first use the form showed "Sign in" briefly after Agree before "Set access password"; it now opens in the right mode; the hint survives a language switch
32. Fix: a clip whose audio outlasts its picture by over half a frame (17 ms at 30 fps) added a black frame at the next cut or the export's end; it is trimmed to its last visible frame

## v1.2.0 (build 70) · 剪辑工作台 / Edit Studio

zh-CN:

1. 新增「剪辑工作台」：从同步素材库勾选素材直接排上多轨时间轴，支持拖拽重排（拖到开头或末尾自动贴合）、分割、掐头去尾、涟漪删除与变速、定格、画中画、分离音轨，以及撤销/重做和常用快捷键
2. AI 自动字幕：本地语音识别把片段里的话转成字幕并自动断句排到时间轴上（离线模型已内置，开箱即用；可选模型规格与语言）
3. AI 人像抠像与画面稳定：抠像去掉人物背后的背景（模型已内置；在导出的成片中生效，预览里不显示）；画面稳定消除手持抖动
4. 关键帧动画：缩放、位置、旋转、不透明度、音量
5. 内置 128 种特效、转场、滤镜与音频效果，可叠加，并逐个调节参数或移除
6. 文字标题排版：字体、字号、字重、颜色、描边、阴影、底色、对齐
7. 多项目管理：剪辑工程保存在 NAS 上，重启后自动恢复上次工程；切换工程时显示「正在打开…」并暂时停用工程下拉，避免打开较慢时看起来像没反应
8. 导出可选分辨率（480p–4K）与画质，成片输出到素材目录的「剪辑」文件夹
9. 4K 素材预览加速：后台生成低分辨率预览代理，拖动时间轴更流畅；代理生成期间先用缩略图垫图。导出始终使用原片
10. 视频拼接台改由开源剪辑引擎 Concat 离线渲染，拼接与掐头去尾更精确
11. 新增「工具 ▸ AI 设置」：AI 搜索用的两个服务地址可以直接在界面里填写（可选功能，默认关闭，地址需自行填写）
12. 剪辑工作台与日志面板支持中英文界面，跟随右上角的语言切换
13. 「更多 ▾」菜单新增「回收站」入口：删除到回收站的文件可在应用内恢复（保留 7 天），也可彻底删除或清空
14. 修复：部分提示框标题显示为内部键名（tagTitle / asDone / exportZipped）、清空回收站的确认框在中文界面显示英文的问题
15. 修复：快速连点两个「套用」或两个「移除」时，后一下会把前一下盖掉（连点两个滤镜，片段上只剩最后一个）。编辑操作现在按顺序执行；命令较慢时，效果链里对应的条目会先变灰，顶栏显示「处理中…」
16. 修复：相机拍的 4K 素材，时间轴上的画面缩略条和素材库的悬停预览长时间出不来，生成时还占满处理器。现在只读取关键帧，几秒内完成；某一条生成出错也不会影响后面的素材
17. 修复：自动剪辑分析较长的 4K 素材太慢，超过十分钟的素材会被整段跳过。长素材现在只取关键帧来分析，快上百倍
18. 修复：保存过的相册项目在刷新页面或换一台设备打开后不出现在相册下拉里（数据没有丢，只是没有加载）。另外相机没连着时，打开页面头一两秒本地素材库是空的；现在本地素材和相册项目先显示，不用等相机
19. 英文界面下导出的成片文件名改为 `Edit-日期-时间.mp4`（自动剪辑为 `Auto-Edit-…`）；中文界面不变
20. 修复：导出中途应用被停掉（升级、重启）后，没导完的半截文件一直留在系统里占空间（一次实测 2GB 多）。现在启动时自动清掉；如果当时成片其实已经导出完成、只是没来得及放进「剪辑」文件夹，会自动补放进去（素材库里已经有同一部时不会重复放）
21. 修复：自动剪辑、视频拼接渲染到一半出错或应用被停掉时，素材库里会留下一个打不开的半截成片。现在先写成临时文件、完成了才改成正式文件；剪辑工作台的成片如果已经导出完成但没能放进素材库（例如空间不够），下次启动会自动补放进去
22. 修复：剪辑工作台打不开时，如果是网络中断或服务正在重启，界面显示「剪辑引擎不可用：Failed to fetch」，容易误以为引擎坏了；现在会说明是连接服务失败，并提示稍后重试。英文界面下，部分提示冒号后面的原因仍是中文的问题也一并修复
23. 修复：升级或重启后，第一次打开包含较长素材的工程要等 50 多秒，期间所有剪辑操作都在排队。原因是检查预览代理是否可用时把长素材整段解码了一遍；现在不论素材多长，两秒内完成
24. 修复：窗口较宽（1920 像素）时「更多 ▾」菜单伸出面板被裁掉一半，「回收站」等入口点不到；现在菜单会自动挪到面板里面。另外剪辑工作台导出、自动剪辑、视频拼接完成后，本地素材库会自己刷新，新成片马上出现在列表里
25. 修复：「重复清理」面板里，每张缩略图下面的文件名和「保留 / 重复」标记被裁掉看不到；现在都显示出来，并加上所在文件夹（鼠标悬停可看完整路径），同名的副本也能分清
26. 修复：开着自动同步时，如果相机网络是通的但读取文件列表失败（相机出错、或相机地址被别的设备占用），日志面板每 12 秒就被同样三行提示刷屏、相机状态灯不停闪烁。现在失败后会逐步拉长重试间隔（30 秒到 10 分钟），同样的失败之后最多 30 分钟提醒一次；手动扫描照常每次都记
27. 修复：窗口不够宽时顶栏放不下（英文界面约 1390 像素宽以下、中文约 1040 以下），状态标签互相重叠，更窄时整页被撑宽、右侧被切掉——现在按钮组自动换到第二行；「添加照片到项目」里的卡片在窗口较矮或较窄时被压扁、文件名被挤掉——现在保持完整高度，放不下可以滚动；「工具 ▾」菜单在较矮的窗口里底部被面板裁掉——现在收在面板里，菜单项多时在菜单内滚动；手机宽度的英文界面里，首次使用的授权面板上「Agree and continue」按钮的文字折成两行、第二行被裁掉——现在两个按钮放不下一行时各占一行；窗口较矮时（1366×768 的笔记本），媒体库里选中一个已保存的项目后，素材网格被上面的工具栏挤得几乎看不见（英文界面下完全没有）——现在网格至少保留一整排卡片的高度，放不下时整个内容区可以上下滚动
28. 修复：剪辑工作台里选了字体，有些字却没有用上（加了花字，部分文字还是原来的样子）。原因是剪辑引擎只认这台 NAS 上装着的字体，名字对不上时不报错、直接换别的字体来画。现在字体改成下拉选择，只列真正能用的字体（新增楷体、得意黑、马善政毛笔楷书、站酷系列等 9 款开源中文字体和彩色表情）；选完立刻显示样张，所选字体里没有的字会列出来并说明由哪个字体补上；老工程里存着的「楷体」「微软雅黑」这类名字，打开时自动换成可用字体。花字体里没有的字，以前补的是日文写法的字形（「直」「真」「者」「角」等几千个字和简体写法不同），现在补的是简体中文字形。任何字体都画不了的生僻字，提示会如实说明「会显示成方框或空白」；用「默认」字体加的标题，再点选时显示成「默认」（以前显示成「Hanken Grotesk（英文）」并挂着一条提示）
29. 修复：窗口较矮时剪辑工作台排不下：1366×768 这一类窗口里排版面板放不下，「颜色」「描边」等设置被「应用排版」按钮挡住——现在整块放得下（「斜体」并到字体一行、相关设置并成一行）；再矮一些（带书签栏，或页面放大到 110% 以上）时间轴会盖住预览底下的播放按钮（⏮ ◀ ▶），点不到——现在预览区保留最小高度，整个工作台放不下时可以在工作区里上下滚动；面板没滚到底时按钮上方有阴影提示
30. 修复：窗口较窄（980 像素以下，含手机）时，剪辑工作台的属性面板浮在预览上，打开后把它自己的开关盖住了、关不掉，页面一滚还会跟着滚走；现在面板固定在屏幕右侧（顶栏下方），不再跟着页面滚动，右上角有关闭按钮，面板里的内容滚动时它也一直留着。手机宽度下空轨道的提示文字不再被裁掉，英文界面里素材卡上的「Imported」角标也不再被裁掉

en-US:

1. New Edit Studio: library media on a multi-track timeline — drag to reorder, split, trim, ripple delete and speed, picture-in-picture, detach audio, undo/redo, shortcuts
2. AI auto-captions: on-device speech recognition turns speech into timeline captions (offline model bundled; size/language selectable)
3. AI cut-out and stabilization: removes the background behind a person (model bundled; exports only, not the preview) and camera shake
4. Keyframes for scale, position, rotation, opacity and volume
5. 128 built-in effects, transitions, filters and audio effects — stackable, each adjustable or removable
6. Text titles: font, size, weight, color, stroke, shadow, background, alignment
7. Multiple projects: stored on the NAS, the last one restored after a restart; switching projects shows "Opening…" so a slow open doesn't look stuck
8. Export at 480p–4K with a quality setting; results go to the "剪辑" (Edits) folder in the media directory
9. Faster 4K preview: low-res proxies are made in the background (thumbnails meanwhile); exports use the originals
10. Video joining now renders offline with the open-source Concat engine: more precise joins and trims
11. New Tools ▸ AI settings: enter the two service addresses AI search uses (optional, off by default)
12. The Edit Studio and log panel come in English too, following the top-bar language switch
13. New Trash entry in the More menu: restore trashed files (kept 7 days), delete them for good, or empty it
14. Fixes: some dialog titles showed internal key names (tagTitle/asDone/exportZipped); the empty-trash confirmation was English in the Chinese UI
15. Fix: applying or removing two effects in quick succession could undo the first; edits now run in order, a pending one dimmed
16. Fix: 4K filmstrip thumbnails took very long and maxed out the processor; only keyframes are read now (seconds); a failing clip no longer affects others
17. Fix: auto-cut analysis skipped 4K clips over ten minutes for being too slow; these are now analyzed from keyframes, about a hundred times faster
18. Fix: saved photo projects were missing from the album list after a reload or on another device; with no camera connected, local files and projects show at once
19. In English, exports are named `Edit-<date>-<time>.mp4` (`Auto-Edit-…` for auto-cut); Chinese UI unchanged
20. Fix: exports interrupted by an upgrade or restart left files taking up space; they are cleaned up at startup, and a finished one left out of the Edits folder is moved in
21. Fix: an auto-cut, join or Edit Studio export cut short by an error left a broken video; results now go to a temporary file first; a finished one left out of the library is moved in later
22. Fix: offline or during a service restart the Edit Studio said "engine unavailable: Failed to fetch"; it now says the service was not reached; English reasons after a colon were sometimes Chinese
23. Fix: after an upgrade or restart, first opening a project with longer clips took 50+ seconds (proxy checks decoded whole clips); now under 2 s
24. Fix: at 1920 px wide the "More ▾" menu stuck out of the panel and was cut in half; it now stays inside. The library also refreshes after exports, auto-cuts and joins
25. Fix: in Duplicate cleanup, file names and Keep/Duplicate labels under thumbnails were cut off; they now show with the folder, telling same-named copies apart
26. Fix: with auto sync on, a camera that answered but could not list files flooded the log every 12 s and blinked the status light; retries now back off (30 s to 10 min) and repeat at most every 30 min
27. Fixes for narrow or short windows: the top bar wraps instead of overlapping; Add-photos cards are no longer squashed; a tall Tools menu stays inside the panel; phone-width English buttons no longer get cut off; on short windows the media grid keeps a full row and scrolls instead of being squeezed to nothing
28. Fix: in the Edit Studio a chosen font was not applied to some characters — the engine only knows fonts installed on this NAS and silently used another. Font is now a drop-down of fonts that really work (9 open-source Chinese fonts and color emoji added) with a preview; missing characters are listed with their fallback font, Simplified Chinese, not Japanese-style; characters no font can draw are reported as such (empty boxes); default-font titles show as Default; old names like KaiTi are mapped
29. Fix: the Edit Studio did not fit on short windows: at 1366×768 the Typography panel hid Color/Stroke behind Apply (now fits); shorter (bookmarks bar or 110%+ zoom) the timeline covered the play buttons under the preview — the preview keeps a minimum height and the workbench scrolls instead; a shadow above Apply shows when more is below
30. Fix: under 980 px wide (phones too) the properties panel covered its own toggle, could not be closed and scrolled off the page; it's now pinned to the screen with a close button; phone-width empty-track hint and English Imported badge are no longer cut off

## v1.2.0 (build 69) · 剪辑工作台 / Edit Studio

zh-CN:

1. 新增「剪辑工作台」：从同步素材库勾选素材直接排上多轨时间轴，支持拖拽重排（拖到开头或末尾自动贴合）、分割、掐头去尾、涟漪删除与变速、定格、画中画、分离音轨，以及撤销/重做和常用快捷键
2. AI 自动字幕：本地语音识别把片段里的话转成字幕并自动断句排到时间轴上（离线模型已内置，开箱即用；可选模型规格与语言）
3. AI 人像抠像与画面稳定：抠像去掉人物背后的背景（模型已内置；在导出的成片中生效，预览里不显示）；画面稳定消除手持抖动
4. 关键帧动画：缩放、位置、旋转、不透明度、音量
5. 内置 128 种特效、转场、滤镜与音频效果，可叠加，并逐个调节参数或移除
6. 文字标题排版：字体、字号、字重、颜色、描边、阴影、底色、对齐
7. 多项目管理：剪辑工程保存在 NAS 上，重启后自动恢复上次工程
8. 导出可选分辨率（480p–4K）与画质，成片输出到素材目录的「剪辑」文件夹
9. 4K 素材预览加速：后台生成低分辨率预览代理，拖动时间轴更流畅；代理生成期间先用缩略图垫图。导出始终使用原片
10. 视频拼接台改由开源剪辑引擎 Concat 离线渲染，拼接与掐头去尾更精确
11. 界面适配窄窗口与手机宽度
12. 新增「工具 ▸ AI 设置」：AI 搜索用的两个服务地址可以直接在界面里填写（可选功能，默认关闭，地址需自行填写）
13. 剪辑工作台与日志面板支持中英文界面，跟随右上角的语言切换
14. 「更多 ▾」菜单新增「回收站」入口：删除到回收站的文件可在应用内恢复（保留 7 天），也可彻底删除或清空
15. 修复：部分提示框标题显示为内部键名（tagTitle / asDone / exportZipped）、清空回收站的确认框在中文界面显示英文的问题
16. 切换工程时显示「正在打开…」并暂时停用工程下拉，避免打开较慢时看起来像没反应
17. 修复：快速连点两个「套用」或两个「移除」时，后一下会把前一下盖掉（连点两个滤镜，片段上只剩最后一个）。编辑操作现在按顺序执行；命令较慢时，效果链里对应的条目会先变灰，顶栏显示「处理中…」
18. 修复：相机拍的 4K 素材，时间轴上的画面缩略条和素材库的悬停预览长时间出不来，生成时还占满处理器。现在只读取关键帧，几秒内完成；某一条生成出错也不会影响后面的素材
19. 修复：自动剪辑分析较长的 4K 素材太慢，超过十分钟的素材会被整段跳过。长素材现在只取关键帧来分析，快上百倍
20. 修复：保存过的相册项目在刷新页面或换一台设备打开后不出现在相册下拉里（数据没有丢，只是没有加载）。另外相机没连着时，打开页面头一两秒本地素材库是空的；现在本地素材和相册项目先显示，不用等相机
21. 英文界面下导出的成片文件名改为 `Edit-日期-时间.mp4`（自动剪辑为 `Auto-Edit-…`）；中文界面不变
22. 修复：导出中途应用被停掉（升级、重启）后，没导完的半截文件一直留在系统里占空间（一次实测 2GB 多）。现在启动时自动清掉；如果当时成片其实已经导出完成、只是没来得及放进「剪辑」文件夹，会自动补放进去（素材库里已经有同一部时不会重复放）
23. 修复：自动剪辑、视频拼接渲染到一半出错或应用被停掉时，素材库里会留下一个打不开的半截成片。现在先写成临时文件、完成了才改成正式文件；剪辑工作台的成片如果已经导出完成但没能放进素材库（例如空间不够），下次启动会自动补放进去
24. 修复：剪辑工作台打不开时，如果是网络中断或服务正在重启，界面显示「剪辑引擎不可用：Failed to fetch」，容易误以为引擎坏了；现在会说明是连接服务失败，并提示稍后重试。英文界面下，部分提示冒号后面的原因仍是中文的问题也一并修复
25. 修复：升级或重启后，第一次打开包含较长素材的工程要等 50 多秒，期间所有剪辑操作都在排队。原因是检查预览代理是否可用时把长素材整段解码了一遍；现在不论素材多长，两秒内完成
26. 修复：窗口较宽（1920 像素）时「更多 ▾」菜单伸出面板被裁掉一半，「回收站」等入口点不到；现在菜单会自动挪到面板里面。另外剪辑工作台导出、自动剪辑、视频拼接完成后，本地素材库会自己刷新，新成片马上出现在列表里
27. 修复：「重复清理」面板里，每张缩略图下面的文件名和「保留 / 重复」标记被裁掉看不到；现在都显示出来，并加上所在文件夹（鼠标悬停可看完整路径），同名的副本也能分清
28. 修复：开着自动同步时，如果相机网络是通的但读取文件列表失败（相机出错、或相机地址被别的设备占用），日志面板每 12 秒就被同样三行提示刷屏、相机状态灯不停闪烁。现在失败后会逐步拉长重试间隔（30 秒到 10 分钟），同样的失败之后最多 30 分钟提醒一次；手动扫描照常每次都记
29. 修复：窗口不够宽时顶栏放不下（英文界面约 1390 像素宽以下、中文约 1040 以下），状态标签互相重叠，更窄时整页被撑宽、右侧被切掉——现在按钮组自动换到第二行；「添加照片到项目」里的卡片在窗口较矮或较窄时被压扁、文件名被挤掉——现在保持完整高度，放不下可以滚动；「工具 ▾」菜单在较矮的窗口里底部被面板裁掉——现在收在面板里，菜单项多时在菜单内滚动；手机宽度的英文界面里，首次使用的授权面板上「Agree and continue」按钮的文字折成两行、第二行被裁掉——现在两个按钮放不下一行时各占一行
30. 修复：剪辑工作台里选了字体，有些字却没有用上（加了花字，部分文字还是原来的样子）。原因是剪辑引擎只认这台 NAS 上装着的字体，名字对不上时不报错、直接换别的字体来画。现在字体改成下拉选择，只列真正能用的字体（新增楷体、得意黑、马善政毛笔楷书、站酷系列等 9 款开源中文字体和彩色表情）；选完立刻显示样张，所选字体里没有的字会列出来并说明由哪个字体补上；老工程里存着的「楷体」「微软雅黑」这类名字，打开时自动换成可用字体。花字体里没有的字，以前补的是日文写法的字形（「直」「真」「者」「角」等几千个字和简体写法不同），现在补的是简体中文字形。任何字体都画不了的生僻字，提示会如实说明「会显示成方框或空白」；用「默认」字体加的标题，再点选时显示成「默认」（以前显示成「Hanken Grotesk（英文）」并挂着一条提示）
31. 修复：排版面板在较矮的窗口里（1366×768 这一类）放不下，「颜色」「描边」等设置被「应用排版」按钮挡住；现在整块放得下（「斜体」并到字体一行、相关设置并成一行），窗口更矮时可以在面板内滚动
32. 修复：窗口较窄（980 像素以下，含手机）时，剪辑工作台的属性面板浮在预览上，打开后把它自己的开关盖住了、关不掉，页面一滚还会跟着滚走；现在面板固定在屏幕右侧（顶栏下方），不再跟着页面滚动，右上角有关闭按钮，面板里的内容滚动时它也一直留着。手机宽度下空轨道的提示文字不再被裁掉

en-US:

1. New Edit Studio: library media on a multi-track timeline — drag to reorder, split, trim, ripple delete and speed, picture-in-picture, detach audio, undo/redo, shortcuts
2. AI auto-captions: on-device speech recognition turns speech into timeline captions (offline model bundled; size/language selectable)
3. AI cut-out and stabilization: removes the background behind a person (model bundled; exports only, not the preview) and camera shake
4. Keyframes for scale, position, rotation, opacity and volume
5. 128 built-in effects, transitions, filters and audio effects — stackable, each adjustable or removable
6. Text titles: font, size, weight, color, stroke, shadow, background, alignment
7. Multiple projects: stored on the NAS, the last one restored after a restart
8. Export at 480p–4K with a quality setting; results go to the "剪辑" (Edits) folder in the media directory
9. Faster 4K preview: low-res proxies are generated in the background (thumbnails meanwhile); exports use the originals
10. Video joining now renders offline with the open-source Concat engine: more precise joins and trims
11. Layout adapts to narrow windows and phone widths
12. New Tools ▸ AI settings: enter the two service addresses AI search uses (optional, off by default)
13. The Edit Studio and log panel also come in English, following the top-bar language switch
14. New Trash entry in the More menu: restore trashed files (kept 7 days), delete them forever, or empty it
15. Fixes: some dialog titles showed internal key names (tagTitle/asDone/exportZipped); the empty-trash confirmation was English in the Chinese UI
16. Switching projects shows "Opening…" and briefly disables the project list, so a slow open no longer looks stuck
17. Fix: applying or removing two effects in quick succession could undo the first; edits now run in order, a pending one dimmed
18. Fix: 4K filmstrip thumbnails took very long and maxed out the processor; only keyframes are read now (seconds); a failing clip no longer affects others
19. Fix: auto-cut analysis skipped 4K clips over ten minutes for being too slow; these are now analyzed from keyframes, about a hundred times faster
20. Fix: saved photo projects were missing from the album list after a reload or on another device; with no camera connected, local files and projects show at once
21. In English, exports are named `Edit-<date>-<time>.mp4` (`Auto-Edit-…` for auto-cut); Chinese UI unchanged
22. Fix: exports interrupted by the app stopping (upgrade, restart) left files taking up space; they are cleaned up at startup, and a finished export left out of the Edits folder is moved in
23. Fix: an auto-cut, join or Edit Studio export interrupted by an error left a broken video; results now go to a temporary file first, and a finished one left out of the library is moved in next start
24. Fix: when the network is down or the service restarts, the Edit Studio said "engine unavailable: Failed to fetch"; it now says the service was not reachable. In English, reasons after a colon were sometimes Chinese
25. Fix: after an upgrade or restart, first opening a project with longer clips took 50+ seconds (proxy checks decoded whole clips); now under 2 seconds
26. Fix: at 1920 px wide the "More ▾" menu stuck out of the panel and was cut in half; it now stays inside. The local library also refreshes after exports, auto-cuts and joins
27. Fix: in Duplicate cleanup, file names and Keep/Duplicate labels under thumbnails were cut off; they now show with the folder, so same-named copies can be told apart
28. Fix: with auto sync on, a camera that answered but could not list its files flooded the log every 12 seconds and blinked the status light; retries now back off (30 s to 10 min) and repeats are logged at most every 30 min
29. Fixes for narrow or short windows: the top bar wraps instead of overlapping; Add-photos cards are no longer squashed; a tall Tools menu stays inside the panel; phone-width English consent and login buttons are no longer cut off
30. Fix: in the Edit Studio a chosen font was not applied to some characters — the engine only knows fonts installed on this NAS and silently used another. Font is now a drop-down of fonts that really work (9 open-source Chinese fonts and color emoji added) with a preview; missing characters are listed with the font that fills them in; missing glyphs in decorative fonts are now Simplified Chinese, not Japanese-style; characters no font can draw are reported as such (empty boxes); titles made with the default font show as Default; old names like KaiTi are mapped to available fonts
31. Fix: on shorter windows (like 1366×768) the Typography panel did not fit and Color/Stroke were hidden behind the Apply button; it now fits and scrolls on even shorter windows
32. Fix: under 980 px wide (phones too) the properties panel covered its own toggle, could not be closed and scrolled off the page; it's now pinned to the screen with a close button. On phones the empty-track hint is no longer cut off

## v1.2.0 (build 67) · 剪辑工作台 / Edit Studio

zh-CN:

1. 新增「剪辑工作台」：从同步素材库勾选素材直接排上多轨时间轴，支持拖拽重排（拖到开头或末尾自动贴合）、分割、掐头去尾、涟漪删除与变速、定格、画中画、分离音轨，以及撤销/重做和常用快捷键
2. AI 自动字幕：本地语音识别把片段里的话转成字幕并自动断句排到时间轴上（离线模型已内置，开箱即用；可选模型规格与语言）
3. AI 人像抠像与画面稳定：抠像去掉人物背后的背景（模型已内置；在导出的成片中生效，预览里不显示）；画面稳定消除手持抖动
4. 关键帧动画：缩放、位置、旋转、不透明度、音量
5. 内置 128 种特效、转场、滤镜与音频效果，可叠加，并逐个调节参数或移除
6. 文字标题排版：字体、字号、字重、颜色、描边、阴影、底色、对齐
7. 多项目管理：剪辑工程保存在 NAS 上，重启后自动恢复上次工程
8. 导出可选分辨率（480p–4K）与画质，成片输出到素材目录的「剪辑」文件夹
9. 4K 素材预览加速：后台生成低分辨率预览代理，拖动时间轴更流畅；代理生成期间先用缩略图垫图。导出始终使用原片
10. 视频拼接台改由开源剪辑引擎 Concat 离线渲染，拼接与掐头去尾更精确
11. 界面适配窄窗口与手机宽度
12. 新增「工具 ▸ AI 设置」：AI 搜索用的两个服务地址可以直接在界面里填写（可选功能，默认关闭，地址需自行填写）
13. 剪辑工作台与日志面板支持中英文界面，跟随右上角的语言切换
14. 「更多 ▾」菜单新增「回收站」入口：删除到回收站的文件可在应用内恢复（保留 7 天），也可彻底删除或清空
15. 修复：部分提示框标题显示为内部键名（tagTitle / asDone / exportZipped）、清空回收站的确认框在中文界面显示英文的问题
16. 切换工程时显示「正在打开…」并暂时停用工程下拉，避免打开较慢时看起来像没反应
17. 修复：快速连点两个「套用」或两个「移除」时，后一下会把前一下盖掉（连点两个滤镜，片段上只剩最后一个）。编辑操作现在按顺序执行；命令较慢时，效果链里对应的条目会先变灰，顶栏显示「处理中…」
18. 修复：相机拍的 4K 素材，时间轴上的画面缩略条和素材库的悬停预览长时间出不来，生成时还占满处理器。现在只读取关键帧，几秒内完成；某一条生成出错也不会影响后面的素材
19. 修复：自动剪辑分析较长的 4K 素材太慢，超过十分钟的素材会被整段跳过。长素材现在只取关键帧来分析，快上百倍
20. 修复：保存过的相册项目在刷新页面或换一台设备打开后不出现在相册下拉里（数据没有丢，只是没有加载）。另外相机没连着时，打开页面头一两秒本地素材库是空的；现在本地素材和相册项目先显示，不用等相机
21. 英文界面下导出的成片文件名改为 `Edit-日期-时间.mp4`（自动剪辑为 `Auto-Edit-…`）；中文界面不变
22. 修复：导出中途应用被停掉（升级、重启）后，没导完的半截文件一直留在系统里占空间（一次实测 2GB 多）。现在启动时自动清掉；如果当时成片其实已经导出完成、只是没来得及放进「剪辑」文件夹，会自动补放进去（素材库里已经有同一部时不会重复放）
23. 修复：自动剪辑、视频拼接渲染到一半出错或应用被停掉时，素材库里会留下一个打不开的半截成片。现在先写成临时文件、完成了才改成正式文件；剪辑工作台的成片如果已经导出完成但没能放进素材库（例如空间不够），下次启动会自动补放进去
24. 修复：剪辑工作台打不开时，如果是网络中断或服务正在重启，界面显示「剪辑引擎不可用：Failed to fetch」，容易误以为引擎坏了；现在会说明是连接服务失败，并提示稍后重试。英文界面下，部分提示冒号后面的原因仍是中文的问题也一并修复
25. 修复：升级或重启后，第一次打开包含较长素材的工程要等 50 多秒，期间所有剪辑操作都在排队。原因是检查预览代理是否可用时把长素材整段解码了一遍；现在不论素材多长，两秒内完成
26. 修复：窗口较宽（1920 像素）时「更多 ▾」菜单伸出面板被裁掉一半，「回收站」等入口点不到；现在菜单会自动挪到面板里面。另外剪辑工作台导出、自动剪辑、视频拼接完成后，本地素材库会自己刷新，新成片马上出现在列表里
27. 修复：「重复清理」面板里，每张缩略图下面的文件名和「保留 / 重复」标记被裁掉看不到；现在都显示出来，并加上所在文件夹（鼠标悬停可看完整路径），同名的副本也能分清
28. 修复：开着自动同步时，如果相机网络是通的但读取文件列表失败（相机出错、或相机地址被别的设备占用），日志面板每 12 秒就被同样三行提示刷屏、相机状态灯不停闪烁。现在失败后会逐步拉长重试间隔（30 秒到 10 分钟），同样的失败之后最多 30 分钟提醒一次；手动扫描照常每次都记
29. 修复：窗口不够宽时顶栏放不下（英文界面约 1390 像素宽以下、中文约 1040 以下），状态标签互相重叠，更窄时整页被撑宽、右侧被切掉——现在按钮组自动换到第二行；「添加照片到项目」里的卡片在窗口较矮或较窄时被压扁、文件名被挤掉——现在保持完整高度，放不下可以滚动；「工具 ▾」菜单在较矮的窗口里底部被面板裁掉——现在收在面板里，菜单项多时在菜单内滚动；手机宽度的英文界面里，首次使用的授权面板上「Agree and continue」按钮的文字折成两行、第二行被裁掉——现在两个按钮放不下一行时各占一行
30. 修复：剪辑工作台里选了字体，有些字却没有用上（加了花字，部分文字还是原来的样子）。原因是剪辑引擎只认这台 NAS 上装着的字体，名字对不上时不报错、直接换别的字体来画。现在字体改成下拉选择，只列真正能用的字体（新增楷体、得意黑、马善政毛笔楷书、站酷系列等 9 款开源中文字体和彩色表情）；选完立刻显示样张，所选字体里没有的字会列出来并说明由哪个字体补上；老工程里存着的「楷体」「微软雅黑」这类名字，打开时自动换成可用字体
31. 修复：花字体（马善政毛笔楷书、站酷系列）里没有的字，以前补上的是日文写法的字形（「直」「真」「者」「角」等几千个字和简体写法不同），现在补上的是简体中文字形
32. 修复：排版面板在较矮的窗口里（1366×768 这一类）放不下，「颜色」「描边」等设置被「应用排版」按钮挡住；现在整块放得下（「斜体」并到字体一行、相关设置并成一行），窗口更矮时可以在面板内滚动

en-US:

1. New Edit Studio: synced-library media on a multi-track timeline — drag to reorder, split, trim, ripple delete and speed, picture-in-picture, detach audio, undo/redo, shortcuts
2. AI auto-captions: on-device speech recognition turns speech into timeline captions (offline model bundled; size and language selectable)
3. AI cut-out and stabilization: removes the background behind a person (model bundled; applies to exports, not the preview) and camera shake
4. Keyframes for scale, position, rotation, opacity and volume
5. 128 built-in effects, transitions, filters and audio effects — stackable, each adjustable or removable
6. Text titles: font, size, weight, color, stroke, shadow, background, alignment
7. Multiple projects: stored on the NAS, the last one restored after a restart
8. Export at 480p–4K with a quality setting; results go to the "剪辑" (Edits) folder in the media directory
9. Faster 4K preview: low-res proxies are generated in the background (thumbnails meanwhile); exports always use the originals
10. Video joining now renders offline with the open-source Concat engine for more precise joins and trims
11. Layout adapts to narrow windows and phone widths
12. New Tools ▸ AI settings: enter the two service addresses AI search uses (optional, off by default; you provide them)
13. The Edit Studio and log panel also come in English, following the top-bar language switch
14. New Trash entry in the More menu: restore trashed files (kept 7 days), delete them forever, or empty it
15. Fixes: some dialog titles showed internal key names (tagTitle / asDone / exportZipped); the empty-trash confirmation was in English in the Chinese UI
16. Switching projects shows "Opening…" and briefly disables the project list, so a slow open no longer looks frozen
17. Fix: applying or removing two effects in quick succession could undo the first; edits now run in order, a pending one is dimmed and the top bar shows "Working…"
18. Fix: 4K filmstrip thumbnails took very long and maxed out the processor; only keyframes are read now (seconds), and one failing clip no longer affects others
19. Fix: auto-cut analysis skipped 4K clips over ten minutes for being too slow; they are now analyzed from keyframes, about a hundred times faster
20. Fix: saved photo projects were missing from the album list after a reload or on another device; with no camera connected, local files and projects show at once
21. In English, exports are named `Edit-<date>-<time>.mp4` (`Auto-Edit-…` for auto-cut); Chinese UI unchanged
22. Fix: exports interrupted by the app stopping (upgrade, restart) left files that took up space; they are cleaned up at startup, and a finished export not yet in the Edits folder is moved there
23. Fix: an auto-cut, join or Edit Studio export interrupted by an error left a broken video; results are now written to a temporary file, and a finished export left out of the library is moved in next start
24. Fix: with the network down or the service restarting, the Edit Studio said "engine unavailable: Failed to fetch"; it now says the service could not be reached. In English, some reasons after a colon were Chinese
25. Fix: after an upgrade or restart, first opening a project with longer clips took 50+ seconds (preview-proxy checks decoded whole clips); now under two seconds
26. Fix: in 1920-px-wide windows the "More ▾" menu stuck out of the panel and was cut in half; it now stays inside. The local library also refreshes after exports, auto-cuts and joins
27. Fix: in Duplicate cleanup, file names and Keep/Duplicate labels under thumbnails were cut off; they now show with each file's folder, so same-named copies can be told apart
28. Fix: with auto sync on, a camera that answered but could not list its files flooded the log every 12 seconds and blinked the status light; retries now back off (30 s to 10 min) and a repeat failure is logged at most every 30 min
29. Fixes for narrow or short windows: the top bar wraps instead of squeezing status pills or overflowing the page; Add photos cards are no longer squashed; a tall Tools menu stays inside the panel; phone-width English consent and login buttons are no longer cut off
30. Fix: in the Edit Studio a chosen font was not applied to some characters: the engine only knows fonts installed on this NAS and silently substituted another. Font is now a drop-down of fonts that really work (9 open-source Chinese fonts added, plus color emoji) with a preview; missing characters are listed with the font that fills them in, and old project names (KaiTi, Microsoft YaHei…) are mapped to available fonts
31. Fix: characters missing from a decorative font were filled in with Japanese-style glyphs (直, 真, 者, 角 and thousands more differ from Simplified Chinese); they are now Simplified Chinese glyphs
32. Fix: on shorter windows (1366×768 and the like) the Typography panel did not fit and Color/Stroke were hidden behind the Apply button; the panel now fits, and scrolls on even shorter windows

# UGOS 应用商店 · 版本更新说明 / Release Notes

提交新版本时复制到开发者门户的「版本更新说明」字段（上限 5000 字符）。
粘贴前删除尚未包含在当前构建中的条目。

## v1.2.0 (build 66) · 剪辑工作台 / Edit Studio

zh-CN:

1. 新增「剪辑工作台」：从同步素材库勾选素材直接排上多轨时间轴，支持拖拽重排（拖到开头或末尾自动贴合）、分割、掐头去尾、涟漪删除与变速、定格、画中画、分离音轨，以及撤销/重做和常用快捷键
2. AI 自动字幕：本地语音识别把片段里的话转成字幕并自动断句排到时间轴上（离线模型已内置，开箱即用；可选模型规格与语言）
3. AI 人像抠像与画面稳定：抠像去掉人物背后的背景（模型已内置；在导出的成片中生效，预览里不显示）；画面稳定消除手持抖动
4. 关键帧动画：缩放、位置、旋转、不透明度、音量
5. 内置 128 种特效、转场、滤镜与音频效果，可叠加，并逐个调节参数或移除
6. 文字标题排版：字体、字号、字重、颜色、描边、阴影、底色、对齐
7. 多项目管理：剪辑工程保存在 NAS 上，重启后自动恢复上次工程
8. 导出可选分辨率（480p–4K）与画质，成片输出到素材目录的「剪辑」文件夹
9. 4K 素材预览加速：后台生成低分辨率预览代理，拖动时间轴更流畅；代理生成期间先用缩略图垫图。导出始终使用原片
10. 视频拼接台改由开源剪辑引擎 Concat 离线渲染，拼接与掐头去尾更精确
11. 界面适配窄窗口与手机宽度
12. 新增「工具 ▸ AI 设置」：AI 搜索用的两个服务地址可以直接在界面里填写（可选功能，默认关闭，地址需自行填写）
13. 剪辑工作台与日志面板支持中英文界面，跟随右上角的语言切换
14. 「更多 ▾」菜单新增「回收站」入口：删除到回收站的文件可在应用内恢复（保留 7 天），也可彻底删除或清空
15. 修复：部分提示框标题显示为内部键名（tagTitle / asDone / exportZipped）、清空回收站的确认框在中文界面显示英文的问题
16. 切换工程时显示「正在打开…」并暂时停用工程下拉，避免打开较慢时看起来像没反应
17. 修复：快速连点两个「套用」或两个「移除」时，后一下会把前一下盖掉（连点两个滤镜，片段上只剩最后一个）。编辑操作现在按顺序执行；命令较慢时，效果链里对应的条目会先变灰，顶栏显示「处理中…」
18. 修复：相机拍的 4K 素材，时间轴上的画面缩略条和素材库的悬停预览长时间出不来，生成时还占满处理器。现在只读取关键帧，几秒内完成；某一条生成出错也不会影响后面的素材
19. 修复：自动剪辑分析较长的 4K 素材太慢，超过十分钟的素材会被整段跳过。长素材现在只取关键帧来分析，快上百倍
20. 修复：保存过的相册项目在刷新页面或换一台设备打开后不出现在相册下拉里（数据没有丢，只是没有加载）。另外相机没连着时，打开页面头一两秒本地素材库是空的；现在本地素材和相册项目先显示，不用等相机
21. 英文界面下导出的成片文件名改为 `Edit-日期-时间.mp4`（自动剪辑为 `Auto-Edit-…`）；中文界面不变
22. 修复：导出中途应用被停掉（升级、重启）后，没导完的半截文件一直留在系统里占空间（一次实测 2GB 多）。现在启动时自动清掉；如果当时成片其实已经导出完成、只是没来得及放进「剪辑」文件夹，会自动补放进去（素材库里已经有同一部时不会重复放）
23. 修复：自动剪辑、视频拼接渲染到一半出错或应用被停掉时，素材库里会留下一个打不开的半截成片。现在先写成临时文件、完成了才改成正式文件；剪辑工作台的成片如果已经导出完成但没能放进素材库（例如空间不够），下次启动会自动补放进去
24. 修复：剪辑工作台打不开时，如果是网络中断或服务正在重启，界面显示「剪辑引擎不可用：Failed to fetch」，容易误以为引擎坏了；现在会说明是连接服务失败，并提示稍后重试。英文界面下，部分提示冒号后面的原因仍是中文的问题也一并修复
25. 修复：升级或重启后，第一次打开包含较长素材的工程要等 50 多秒，期间所有剪辑操作都在排队。原因是检查预览代理是否可用时把长素材整段解码了一遍；现在不论素材多长，两秒内完成
26. 修复：窗口较宽（1920 像素）时「更多 ▾」菜单伸出面板被裁掉一半，「回收站」等入口点不到；现在菜单会自动挪到面板里面。另外剪辑工作台导出、自动剪辑、视频拼接完成后，本地素材库会自己刷新，新成片马上出现在列表里
27. 修复：「重复清理」面板里，每张缩略图下面的文件名和「保留 / 重复」标记被裁掉看不到；现在都显示出来，并加上所在文件夹（鼠标悬停可看完整路径），同名的副本也能分清
28. 修复：开着自动同步时，如果相机网络是通的但读取文件列表失败（相机出错、或相机地址被别的设备占用），日志面板每 12 秒就被同样三行提示刷屏、相机状态灯不停闪烁。现在失败后会逐步拉长重试间隔（30 秒到 10 分钟），同样的失败之后最多 30 分钟提醒一次；手动扫描照常每次都记
29. 修复：窗口不够宽时顶栏放不下（英文界面约 1390 像素宽以下、中文约 1040 以下），状态标签互相重叠，更窄时整页被撑宽、右侧被切掉——现在按钮组自动换到第二行；「添加照片到项目」里的卡片在窗口较矮或较窄时被压扁、文件名被挤掉——现在保持完整高度，放不下可以滚动；「工具 ▾」菜单在较矮的窗口里底部被面板裁掉——现在收在面板里，菜单项多时在菜单内滚动；手机宽度的英文界面里，首次使用的授权面板上「Agree and continue」按钮的文字折成两行、第二行被裁掉——现在两个按钮放不下一行时各占一行

en-US:

1. New Edit Studio: pick media from the synced library onto a multi-track timeline — drag to rearrange, split, trim, ripple delete and speed, picture-in-picture, detach audio, undo/redo, shortcuts
2. AI auto-captions: on-device speech recognition turns speech into timeline captions (offline model bundled; model size and language selectable)
3. AI portrait cut-out and stabilization: remove the background behind a person (model bundled; visible in exports, not the preview) and remove camera shake
4. Keyframes for scale, position, rotation, opacity and volume
5. 128 built-in effects, transitions, filters and audio effects — stackable, each adjustable or removable
6. Text titles: font, size, weight, color, stroke, shadow, background, alignment
7. Multiple projects: stored on the NAS, the last one restored after a restart
8. Export at 480p–4K with a quality setting; results go to the "剪辑" (Edits) folder in the media directory
9. Faster 4K preview: low-res proxies are generated in the background (thumbnail placeholders meanwhile); exports always use the original footage
10. Video joining now renders offline with the open-source Concat engine for more precise joins and trims
11. Layout adapts to narrow windows and phone widths
12. New Tools ▸ AI settings: enter the two service addresses AI search uses in the app (optional, off by default; you provide them)
13. The Edit Studio and log panel also come in English, following the top-bar language switch
14. New Trash entry in the More menu: trashed files can be restored (kept 7 days), deleted forever, or emptied
15. Fixes: some dialog titles showed internal key names (tagTitle / asDone / exportZipped); the empty-trash confirmation showed English in the Chinese UI
16. Switching projects shows "Opening…" and briefly disables the project list, so a slow open no longer looks frozen
17. Fix: applying or removing two effects in quick succession could undo the first one. Edits now run in order; while one is pending its chain item is dimmed and the top bar shows "Working…"
18. Fix: filmstrip thumbnails for 4K camera clips (timeline strips and hover preview) took very long and maxed out the processor. Only keyframes are read now, finishing in seconds; an error on one clip no longer affects others
19. Fix: auto-cut analysis of long 4K clips was so slow that clips over ten minutes were skipped. Long clips are now analyzed from keyframes — about a hundred times faster
20. Fix: saved photo projects were missing from the album list after a reload or on another device. Also, with the camera not connected the local library stayed empty for a second or two; local files and projects now show at once
21. In English, exports are named `Edit-<date>-<time>.mp4` (`Auto-Edit-…` for auto-cut); Chinese UI unchanged
22. Fix: when the app was stopped during an export (upgrade, restart), unfinished files stayed on disk and took up space; they are now cleaned up at startup. An export that had finished but was never moved into the Edits folder is placed there automatically unless an identical copy exists
23. Fix: an auto-cut or join interrupted by an error or by the app being stopped left a broken video. Results are now written to a temporary file and renamed only once complete. An Edit Studio export that finished but could not be placed in the library (no space, say) is placed there next start
24. Fix: when the Edit Studio could not be opened because the network was down or the service was restarting, it said "Edit engine unavailable: Failed to fetch"; it now says the service could not be reached, retry shortly. Also: in English, the reason after the colon in some messages was still Chinese
25. Fix: after an upgrade or restart, first opening a project with longer clips took 50+ seconds with every edit waiting: checking preview proxies decoded long clips in full. Now under two seconds whatever the clip length
26. Fix: in wide windows (1920 px) the "More ▾" menu stuck out of the panel and was cut in half, so entries like Trash could not be clicked; it now stays inside. The local library also refreshes after an export, auto-cut or join
27. Fix: in Duplicate cleanup, the file name and Keep/Duplicate label under each thumbnail were cut off. They now show with each file's folder (hover for the full path), so same-named copies can be told apart
28. Fix: with auto sync on, a camera that answered but could not list its files flooded the log every 12 seconds and made the status light blink. Retries now back off (30 s to 10 min) and repeat failures are logged at most once per 30 min; manual scans log each time
29. Fixes for narrow or short windows: the top bar now wraps instead of squeezing status pills or overflowing the page (needed ~1390 px in English, ~1040 in Chinese); Add photos cards are no longer squashed (file names hidden); a tall Tools menu stays inside the panel and scrolls; on phone-width English screens the first-run Agree button is no longer cut

## v1.1.0 (build 43) · 素材整理与 AI 能力 / Media tools & AI

zh-CN:

1. 新增 AI 语义搜索：用一句自然语言（如「白色的鸭子」）搜索照片视频，本地视觉模型自动为素材生成中文描述并建立索引，支持按相关度排序
2. 新增视频悬停刮擦：网格视图中鼠标悬停在视频卡片上即可预览整段视频的画面缩略条
3. 新增相似素材查找：在照片预览中一键查找视觉相似的照片，便于比较挑选
4. 新增重复文件清理：自动识别完全重复的文件，按组选择后一键移入回收站（可恢复）
5. 界面优化：工具栏精简重组，低频功能收进「工具」「更多」菜单；语义搜索、重复清理等新功能均有中文界面
6. 新增画质优化管线：预设风格（标准/鲜明/柔和/单色）、色温冷暖、暗角、拉直、降噪、HDR 增强，可组合应用于导出
7. 移除地图视图（Luna 相机不记录 GPS 航点信息，功能与硬件不匹配）

en-US:

1. AI semantic search: find photos and videos with a natural-language phrase; an on-device vision model captions your media locally and ranks results by relevance
2. Video hover scrubbing: hover a video card in the grid to preview its frames
3. Find similar: locate visually similar photos from any preview for easy comparison
4. Duplicate cleanup: groups exact duplicate files and moves the selected ones to the restorable trash
5. UI refresh: streamlined toolbar with low-frequency actions collapsed into Tools / More menus
6. New image-enhancement pipeline: style presets, temperature, vignette, straighten, denoise and HDR boost, freely combinable on export
7. Removed the map view (the Luna camera does not record GPS waypoints)

## v1.1.0 (build 9)

zh-CN:

1. 新增 Live 动态图预览：点开先看静帧，可一键切换播放动态片段
2. 新增 360 全景照片球面环视：按住拖动变换视角，滚轮缩放视野
3. 相机文件列表支持表头排序（文件名/来源/类型/拍摄日期/大小），默认最新拍摄在前
4. LRV 与视频文件在列表中直接显示缩略图
5. Web 界面升级为加密访问（HTTPS），首次打开请按浏览器提示确认证书
6. 首次使用提供「同意/不同意」的明确选择，应用内可随时查看隐私政策与用户协议
7. 修复通过 UGOS 内网穿透远程访问应用失败的问题
8. 首次使用流程调整：先完成隐私授权（可选择同意或不同意），再设置访问密码
9. 新增本地照片挑选模式：逐张全屏审片，入选/落选一键标记（NAS 持久保存），支持筛选查看与一键导出精选、批量删除落选
10. 新增相册与项目：按拍摄日期自动归组、可命名保存项目并随时添加照片
11. 新增「自动选片」：本地智能分析照片质量并按连拍聚类推荐最佳照片，一键应用为入选
12. 导出支持一键画质优化与自定义文字水印
13. 自动选片可检测疑似模糊照片并一键标记为落选
14. 新增「自动剪辑」：本地检测视频高光片段，与入选照片自动组成配乐成片（15/30/60 秒）
12. 删除改为进回收站（保留 7 天可恢复），新增回收站管理面板
13. 挑选模式新增两张对比 (C) 与入选照片幻灯片放映 (P)
14. 照片预览显示拍摄参数（机型/镜头/焦距/光圈/快门/ISO）

en-US:

1. Live Photo preview: open the still and play the motion clip with one tap
2. 360 panorama look-around with a perspective view; drag to rotate, scroll to zoom
3. Sort the camera file list by name, source, type, date, or size; newest first by default
4. LRV and video files now show thumbnails in the lists
5. The web console now uses encrypted HTTPS access; confirm the certificate prompt on first visit
6. First launch offers an explicit agree/decline choice, with the privacy policy and terms available in-app at any time
7. Fixed remote access through the UGOS relay failing to open the app
8. First-run flow now asks for privacy consent (agree or decline) before setting the access password
9. New local photo culling mode: full-screen review with keep/reject marks persisted on the NAS, plus filtering, one-tap export of keepers, and bulk delete of rejects
10. Albums and projects: automatic grouping by shoot date, plus named projects you can keep adding photos to
11. Auto select: fully local photo quality analysis with burst clustering, one tap to apply the recommended keeps
12. Exports support one-tap auto enhance and custom text watermark
13. Auto select detects suspected blurry photos for one-tap rejection
14. Auto cut: detects video highlights locally and assembles a scored montage with your photos (15/30/60 s)
12. Deleted files now go to a trash folder kept for 7 days, with a trash management panel
13. Cull mode adds side-by-side compare (C) and a slideshow of kept photos (P)
14. Photo preview now shows shooting parameters (model/lens/focal/aperture/shutter/ISO)

## v1.1.0 (build 20) · 安全与合规强化 / Security & compliance hardening

zh-CN:

1. 隐私政策全面扩充（2026-09-25 版）：新增运营者信息、投诉与举报渠道、已收集个人信息清单、与第三方共享个人信息清单、用户权利及行权途径、跨境传输说明与儿童信息说明
2. 新增「撤回授权」：在隐私政策页一键撤回同意并清除应用数据（素材文件不受影响），应用回到首次使用状态
3. 商店版彻底移除应用内 Wi-Fi 表单与扫描功能（界面与后端接口均不再提供），隐私描述与实际行为保持一致
4. 自部署版记住的 Wi-Fi 密码改为加密存储，不再以明文形式落盘
5. 相机连接认证数据改为按设备配置（首次运行自动生成独立配置，可按设备覆盖），不再完全依赖内置固定值
6. 修复素材目录中存在符号链接时可能被用于读取目录之外文件的安全问题

en-US:

1. Privacy policy greatly expanded (2026-09-25): operator information, complaint & reporting channels, list of collected personal information, list of third-party sharing, user rights with real exercise paths, cross-border transfer statement, and children's information statement
2. New "Withdraw consent" action: revoke consent and clear app data from the privacy page (media files are untouched), returning the app to its first-run state
3. The store version has fully removed the in-app Wi-Fi form and scanning (hidden in the UI and disabled in the backend), keeping the policy consistent with actual behavior
4. Remembered Wi-Fi passwords in self-hosted deployments are now stored encrypted instead of in plaintext
5. Camera connection authentication data is now per-device (auto-generated on first run, overridable per device) instead of relying solely on a compiled-in constant
6. Fixed a security issue where symbolic links inside the media folder could be used to read files outside the folder
