# 信号覆盖 (signal-coverage) v1.5.0

Native 信号覆盖插件:按每个节点的发现列表(邻居 RSSI / SNR / 接收率 / 邻居表位图)
估算邻居距离,还原全网相对布局,给每个节点画一个信号覆盖圈——圈里是它能听到的
邻居,互相听得到的节点两个圈互相包含。接收率越高、RSSI 越好,估计距离越近。
移植自 hplc-coverage,布局算法与参考实现逐字节一致。

Native signal-coverage plugin: estimates neighbour distance from each node's
discover list (neighbour RSSI / SNR / receive rate / neighbour-table bitmap),
restores the relative network layout and draws a coverage circle around every
node - the circle contains the neighbours it can hear, and mutually hearing
nodes have circles containing each other. Ported from hplc-coverage; the layout
algorithm is byte-identical to the reference.

## 画面 / View

- 左侧覆盖画布:背景网格(间距可设)、缩放(滚轮,以指针为中心)、平移(拖拽)、复位(双击)。
  Left canvas: background grid (spacing configurable), wheel zoom around the
  pointer, drag to pan, double-click to reset.
- 右侧选中节点面板:查看节点下拉框、覆盖半径(双链路时分行)、代理、邻居表
  (报文数 / RSSI / SNR / 估算距离 / 单向或双向)。点击节点、下拉列表或表格行切换选中。
  Right panel: node picker, coverage radius (per link when dual), proxy, and the
  neighbour table (count / RSSI / SNR / estimated distance / one-way or both).
  Click a node, a list entry or a table row to select it.
- 工具栏:距离依据(综合 / RSSI / 报文数)、网格间距、显示所有圈、显示所有链路、
  适应视图、暂停。主题跟随主界面。
  Toolbar: distance basis (fused / RSSI / count), grid spacing, show all
  circles, show all links, fit to view, pause. Theme follows the host.

## 数据来源 / Data sources

- 国网 GW_2022 / GW_2026:单跳发现列表(RFDL)的邻居位图 + 信道信息
  (RSSI / SNR / 接收率),以及 MMe 发现列表。
  GW_2022 / GW_2026 single-hop discover lists: neighbour bitmap plus channel
  info (RSSI / SNR / receive rate), and MME discover lists.
- 南网 NW_2021 / NW_2026:MME 发现列表(邻居位图)。
  NW_2021 / NW_2026 MME discover lists (neighbour bitmap).
- 接收率按「收到的报文数 / 统计窗口」换算后参与距离估计(与参考算法同一比例)。
  Receive rates are converted to a count over the statistics window and take
  part in the distance estimate (same ratio as the reference algorithm).
- 已知限制:当前宿主只把标记为拓扑事件的发现列表交给进程内插件,南网单跳无线
  发现列表(信道信息)未带该标记,因此南网抓包下只有邻居位图、没有 RSSI/SNR;
  国网抓包不受影响。
  Known limitation: the host only hands discover lists marked as topology
  events to in-process plugins; NW single-hop wireless discover lists (which
  carry the channel info) are not marked, so NW captures show neighbour
  bitmaps without RSSI/SNR. GW captures are unaffected.

## 设置 / Settings

市场对话框「设置」页可改:距离依据、过期窗口(帧)、显示所有圈、显示所有链路、
网格间距,以及 HPLC / RF 两套信号模型参数(参考 RSSI P0、路径损耗指数)。
The market dialog's settings page exposes: distance basis, expiry window
(frames), show all circles, show all links, grid spacing, and the HPLC / RF
signal-model parameters (reference RSSI P0, path-loss exponent).

## 平台 / Platforms

- Windows x86_64: `cpp_coverage.dll`(Qt6 + MinGW,字节接口 wire 11)。
  本包不含 Linux 二进制;Linux 用户请等待后续版本。
  Windows x86_64 only in this package; a Linux binary may follow later.

## 宿主要求 / Host requirements

- 主程序 ≥ 2.4.4 且为 protobuf 字节接口构建(wire 11,开发分支
  feat/plugin-protobuf-ipc 及之后的正式发布版)。旧结构体接口的宿主无法加载本包。
  Requires a protobuf byte-interface host (wire 11), i.e. builds from
  feat/plugin-protobuf-ipc onwards; struct-interface hosts cannot load it.
