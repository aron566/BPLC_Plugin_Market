# BPLC 插件市场

BPLC STA Monitor 的官方插件市场。所有插件经过审核，支持在线安装与离线安装。

## 市场结构

```
BPLC_Plugin_Market/
├── market.json          # 插件索引(市场清单)
├── plugins/             # 插件包(每个子目录一个插件)
│   ├── js-echo/
│   │   ├── plugin.json  # 插件清单
│   │   ├── parser.js    # 插件代码
│   │   └── README.md    # 插件说明
│   └── ...
├── update_market_json.py  # 由 plugins/ 下的包重新生成 market.json(含 sha256)
├── aggregate_community.py # 社区插件聚合(见下)
└── docs/
    └── SUBMISSION.md    # 插件提交与发布规范(官方/社区两条路径、校验流程)
```

## market.json 格式

```json
{
  "version": 1,
  "updated": "2026-12-25T00:00:00Z",
  "plugins": [
    {
      "name": "js-echo",
      "display_name": "JS 回显解析器",
      "display_name_en": "JS Echo Parser",
      "description": "...",
      "description_en": "...",
      "category": "diagnosis",
      "author": "bplc",
      "readme_url": "https://raw.githubusercontent.com/aron566/BPLC_Plugin_Market/main/readme/js-echo.md",
      "versions": [
        {
          "version": "1.0.0",
          "url": "https://github.com/aron566/BPLC_Plugin_Market/raw/main/plugins/js-echo/js-echo-1.0.0.zip",
          "sha256": "<包文件字节的 SHA-256,64 位小写十六进制>",
          "size": 11234,
          "min_app_version": "1.3.0",
          "updated_at": "2026-10-02",
          "platforms": [],
          "abi": ""
        }
      ]
    }
  ]
}
```

每个版本一条 `versions[]` 记录:`url` 为包的 https 下载地址,`sha256` 为包文件
字节的 SHA-256(客户端下载后强制比对,缺失或对不上拒装),`platforms` 为空表示
全平台(脚本插件),native 插件写适用平台 ID。官方 `market.json` 不手写:把包放进
`plugins/<name>/` 后运行 `python3 update_market_json.py` 重新生成(自动算 sha256、
size,并从包内二进制推断 platforms)。字段与发布流程见
[docs/SUBMISSION.md](docs/SUBMISSION.md)。

## 插件分类

- **协议解析**: 扩展协议解析能力
- **诊断**: 帧异常检测、链路诊断
- **报表分析**: 统计、报表生成
- **图形**: 自定义可视化

## 安装方式

### 在线安装
主程序 → 插件市场 → 浏览 → 安装

### 离线安装
主程序 → 插件管理 → 从文件安装 → 选择 .zip 包

## 社区插件聚合（community.json）

`.github/workflows/community-aggregate.yml` 每 30 分钟运行 `aggregate_community.py`（做法参照 magpie 的 `tagged` 工作流）：搜索 GitHub topic `bplc-plugin`（`archived:false fork:false`，跳过官方 owner），按 stars 从高到低、8 个并发读取各仓库根目录 `market.json`（≤1 MiB，每个最多试 3 次、每次 30 s；只解析 JSON，不执行任何代码），直到凑满 50 个有可列插件的仓库（客户端最多列 50 个；每轮最多尝试 200 个仓库、读取时间硬上限 10 min：每次读取的超时与限流等待都截到剩余时间内，超时后不再发起新读取）。条目按与客户端相同的规则过滤（安全插件名、64 位 sha256、https 包地址），`author` 统一写为仓库 owner，同仓重名只留第一条；每仓最多 32 条、每条最多 10 个版本（取最高版本）、单条 ≤64 KiB；整份目录按紧凑序列化后的总大小封顶 4 MiB（客户端硬上限 8 MiB），超出时按 stars（同 stars 按 owner/repo）确定性截断。

结果写入 `dist` 分支的 `community.json`（单个 orphan commit，强推覆盖），每轮都以当前时间重写 `generated`。容错：搜索首页失败则整轮不发布；后续页失败或 `incomplete_results` 时，上一版里本轮搜索未列出的仓库原样保留；单个仓库读取未得到答复（网络错误、5xx、限流、超出时间上限）时保留上一版该仓库的条目；404、超 1 MiB、非法 JSON 或无可列条目则移除。上一版目录用 git 从 `dist` 分支读取（同样 ≤8 MiB）。工作流不使用第三方 action，发布前先跑自测；改动聚合脚本的 PR 由 `community-aggregate-test.yml` 跑自测。

客户端先读 `https://raw.githubusercontent.com/aron566/BPLC_Plugin_Market/dist/community.json`（这个官方地址与官方 feed 用同一镜像前缀，即开启镜像时经镜像拉取；`BPLC_MARKET_CATALOG` 指定的自定义地址原样请求），目录缺失、`version`≠1、超过 48 h、超前本机 1 h 以上或校验后为空时才回落到实时 GitHub 搜索。各社区仓库的 `market.json`（实时搜索时）和社区插件的包地址不走镜像。

首次启用：*Settings → Actions → General → Workflow permissions* 选 *Read and write*，然后在 *Actions → community-aggregate* 手动 *Run workflow* 一次。离线自测：`python3 test_aggregate_community.py`。

## 安全与校验

本市场没有作者签名/市场签名,完整性靠 SHA-256 校验 + 服务器校验和锚定:

- **包校验**:`market.json` 每个版本带包的 `sha256`,客户端在线安装时下载后
  强制比对,无 sha256 或对不上直接拒装。离线包(从文件安装)不做校验,请只装
  可信来源的包。
- **清单锚定**:客户端先直连校验服务
  `https://market.aron566.dpdns.org/api/manifest`(永不走镜像)取官方 feed 与
  社区目录的 SHA-256,再拉文件比对;对不上硬失败,镜像只能传文件、改不了
  内容。校验服务不可达时回落到未锚定模式并在界面明示。
- **社区插件未审阅**:社区条目的 sha256 由作者在自己仓库的 `market.json` 里
  自报,聚合只做格式过滤;`author` 强制显示为仓库 owner。sha256 保证装到的
  字节与作者公布的一致,不保证插件本身安全。
- 所有官方插件经代码审核;插件运行在独立进程,崩溃不影响主程序。
