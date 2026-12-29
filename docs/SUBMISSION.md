# 插件提交与发布规范

新插件有两条发布路径:

- **官方插件**:包进本仓库 `plugins/<name>/`,经审核后列入官方 `market.json`。
- **社区插件**:包和清单放在作者自己的 GitHub 仓库,打 topic `bplc-plugin`,
  由聚合工作流自动收录,界面标注未审阅。

两条路径的完整性机制相同:**没有作者签名/市场签名**,靠每版本公布的
SHA-256 校验 + 服务器校验和锚定(见文末「校验流程」)。作者要做的就是把包
打好、算对 sha256、把清单写对。

## 清单 (plugin.json)

包内根目录放 `plugin.json`:

| 字段 | 必填 | 说明 |
|------|------|------|
| name | 是 | 插件唯一名(小写字母、数字、连字符) |
| version | 是 | 语义版本 (x.y.z) |
| runtime | 是 | js / lua / native |
| entry | 是 | 入口文件。脚本插件:确切文件名(如 `parser.js`)。native 插件:裸库名(如 `cpp_coverage`,客户端按平台解析为 `libcpp_coverage.so` / `cpp_coverage.dll`);显式文件名(`*.so`/`*.dll`)仍兼容 |
| api_version | 是 | 插件要求的**最低**宿主 api 版本(整数,当前填 1)。宿主 api ≥ 该值即加载、无上限;高于宿主则拒绝加载并写明双方版本 |
| protocol_id | 否 | 协议解析器才填(大写、下划线,如 `NW_2026`):声明后进协议下拉框并标注 (Ext),同名内置与外置并列,不得覆盖内置解析器。纯二次分析/纯面板插件不填,以 `name` 为独立身份只订阅解析结果 feed,不进下拉框 |
| display_name / display_name_en | 否 | 显示名(中文/英文),建议都填 |
| description / description_en | 否 | 描述(中文/英文) |
| author | 否 | 作者自述。社区插件界面显示的作者以仓库 owner 为准,不取此字段 |
| graphics | 否 | 是否提供图形能力(默认 false) |
| provides_windows | 否 | 解析器插件是否自带窗口/字段树/字节视图。外置解析器选中后宿主隐藏自己的表格、字段树等窗口,由插件提供;脚本解析器须声明此项并自带界面,未声明加载时会告警 |
| min_wire_version | 否 | 要求的最低 wire 协议版本(整数)。宿主 wire ≥ 该值即接受;形态非法按无效清单拒绝 |
| min_app_version | 否 | 要求的最低主程序版本(点分数字,如 `2.4.4`) |
| id | 否 | 兼容字段,同 name |

兼容口径:只声明最低版本,不声明上限。已发布插件的旧版本在宿主演进后仍须
能加载,保持兼容是宿主的义务;插件不要预先声明「兼容到某未来版本」。

## 打包

插件目录打包为 zip,`plugin.json` 在包根目录:

```
js-echo-1.0.0.zip
├── plugin.json
├── parser.js
└── README.md
```

native 插件:一个包可带多个平台二进制(多平台发布),entry 用裸库名:

```
cpp-coverage-1.0.0.zip
├── plugin.json          # entry: "cpp_coverage"
├── libcpp_coverage.so   # linux-x86_64
├── cpp_coverage.dll     # windows-x86_64 (有则带上)
└── README.md
```

包文件名用 `<name>-<version>.zip`。包一旦发布不要再改字节:改了 sha256 就
对不上,已公布的版本会被客户端拒装;修复请发新版本号。

## 计算 sha256

`sha256` 是**包文件本身字节**的 SHA-256,64 位小写十六进制:

```sh
sha256sum js-echo-1.0.0.zip        # Linux
shasum -a 256 js-echo-1.0.0.zip    # macOS
certutil -hashfile js-echo-1.0.0.zip SHA256   # Windows
```

## 官方插件发布

1. 把包放进 `plugins/<name>/<name>-<version>.zip`,插件说明放
   `readme/<name>.md`。
2. 新插件先在 `update_market_json.py` 的 `PLUGINS_META` 里加一条元数据
   (显示名、描述、category、author、min_app_version);新版本一般不用改。
3. 运行 `python3 update_market_json.py` 重新生成 `market.json`:脚本自动算
   每包的 sha256 与 size,生成下载 URL,并从包内二进制推断 `platforms`
   (`.so`→linux-x86_64,`.dll`→windows-x86_64;脚本插件为空=全平台)。
   如需覆盖,在 `PLUGINS_META[<name>]["version_platforms"]` 按版本显式指定。
   不要手改 `market.json` 里的 sha256。
4. 提 PR,审核通过合并后即上线。维护者随后刷新校验服务的锚定清单
   (feed 的 SHA-256),刷新前客户端对新 feed 明示未锚定,不影响安装。

## 社区插件发布

1. 在自己的 GitHub 仓库(非 fork、未归档)根目录放 `market.json`,格式与
   官方相同:`plugins[]` 每条含 `name`、显示名、描述、`versions[]`;每版本
   必须有 `version`、https 的包 `url`、64 位 `sha256`,可选
   `min_app_version` / `min_api_version` / `min_wire_version` / `platforms`。
   包可以放在本仓库 Release 或任何 https 地址;`readme_url` 如填也须 https。
2. 给仓库打 topic **`bplc-plugin`**。
3. 聚合工作流每 30 分钟搜索该 topic,读取各仓库根目录 `market.json`
   (≤1 MiB,只解析 JSON、不执行代码),按与客户端相同的规则过滤:插件名
   安全、sha256 为 64 位十六进制、包地址 https;不合格的版本/条目直接丢弃,
   `author` 统一改写为仓库 owner,同仓重名只留第一条。每仓最多列 32 条、
   每条最多 10 个版本(取最高版本)。
4. 收录结果发布到本仓库 `dist` 分支的 `community.json`,客户端优先读它,
   缺失/过期时回落实时 GitHub 搜索。更新插件只需改自己仓库的包与
   `market.json`(新版本加一条 `versions[]` 并算新 sha256),下一轮聚合
   自动跟上。

注意:社区插件未经审核,界面会标注未审阅、作者显示为仓库 owner。同名插件
以来源区分身份(官方/某社区仓库),不会互相顶替;替换已装插件的来源时客户
端会要求用户确认。

## 校验流程(客户端)

1. **锚定清单**:客户端先直连
   `https://market.aron566.dpdns.org/api/manifest`(永不走镜像),拿到官方
   feed 与社区目录的官方 URL + SHA-256。
2. **清单比对**:拉到的 `market.json` / `community.json` 字节与锚定值比对,
   不等硬失败——文件可以走镜像加速,但镜像改不了内容。校验服务不可达、
   或某清单尚未发布锚定值时,回落到未锚定模式并在界面明示。
3. **包比对**:在线安装下载包后与清单里该版本的 `sha256` 比对,缺失或
   对不上拒装、不部署。社区包地址与社区仓库的 `market.json` 不走镜像,
   直连作者公布的 https 地址。
4. **版本预检**:下载前按 feed 的 `min_app_version` / `min_api_version` /
   `min_wire_version` 预检,安装前再按包内 `plugin.json` 复检;要求高于
   宿主则拒装并写明双方版本。
5. **离线包不校验**:从文件安装的 zip 没有清单可比,不做 sha256 校验,
   请只装可信来源的包。

## 审核清单(官方插件)

- [ ] 清单字段完整,中英文齐全
- [ ] protocol_id 不与内置解析器冲突(解析器插件)
- [ ] 无恶意代码(JS/Lua:无网络/文件系统访问)
- [ ] 图形插件:render 必须在 100ms 内返回
- [ ] 解析插件:parse 必须在 50ms 内返回
- [ ] 提供 README 说明
- [ ] `market.json` 由 `update_market_json.py` 重新生成,sha256 与包一致
