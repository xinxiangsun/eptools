# eptools 使用手册

## 四步提交和取回结果

升级到 `eptatools 0.5.0` 并配置 SSH 后，只需使用 `EPPipelineClient`。以下示例使用虚构源和观测参数。提交时请换成实际值。

```python
from getpass import getpass
from eptools import EPPipelineClient

client = EPPipelineClient(input("服务器用户名："), getpass("服务器密码："))

# 1. 输入参数
params = client.parameters(
    "wxt",
    name="example-source",
    obs_id=["00000000001"], cmos_id=["32"],
    ra=123.45, dec=-12.3, T0_GCN="2000-01-01T00:00:00.000",
    nH_Galactic=None, z=None,
)
# 2. 提交后记下任务 ID
job = client.submit(params)
print(job.job_id)
# 3. 查询一次，处理期间可反复查询
state = client.status(job)
print(state)
# 4. 完成后下载
if state["state"] == "completed":
    print(client.download(job, "~/eptools-results/example-source"))
```

`parameters()` 可直接接收 EFXT 源表列名，也保留原有 Python 字段名。可空字段接受 `None` 或空字符串。表中的坐标和位置误差用度，时间用 ISO UTC，`nH_Galactic` 用 `10^22 cm^-2`。

| 流程 | 必填 EFXT 列 | 可空 EFXT 列 |
| --- | --- | --- |
| WXT | `name`、`obs_id`、`cmos_id`、`ra`、`dec`、`T0_GCN` | `pos_error`、`nH_Galactic`、`z`、`GRB`、`GBM_cover`、`auto_obs` |
| FXT | `name`、`best_ra`、`best_dec`、`T0`、`nH_Galactic` | `z`、`auto_obs` |

WXT 的 `obs_id` 和 `cmos_id` 可传等长列表。自主后随的源表按转动前、转动后的观测号分组。旧版快照要求转动后使用 CMOS14 和 CMOS37，beta 快照使用输入指定的 CMOS。`auto_obs` 留空按普通观测处理。FXT beta 光谱拟合要求提供 `nH_Galactic`，旧版快照在缺省时采用 `0.0`。红移回退值来自该快照的拟合配置。FXT 数据中心凭据通过构造客户端时的 `ep_username`、`ep_password` 提供。

重新打开 Python 后，可通过 `client.status(job_id, pipeline="wxt")` 和 `client.download(job_id, pipeline="wxt")` 继续。需要验证码或人工审核时，使用本手册相应章节的任务操作。

### 直接使用 EFXT beta 的源和配置对象

每次提交一个源。只安装公开客户端时，使用上面的 `parameters()` 和下面的 `config_overrides`。如果本机已有对应的 EFXT beta 包，也可直接传入它的原生源对象。两种方式在服务端使用相同的分析入口。

```python
from wxt_pipeline import WXTSource, WXTConfig

wxt_source = WXTSource(
    name="example-source", ra_deg=123.45, dec_deg=-12.3,
    trigger_time="2000-01-01T00:00:00", observations=[("00000000001", "32")],
)
wxt_cfg = WXTConfig()
wxt_cfg.timing.rebin.sn_threshold = 4.0
wxt_job = client.submit(wxt_source, config=wxt_cfg)
```

FXT 需要已配置数据中心账号的客户端。每个示例会单独提交任务。

```python
from fxt_pipeline import FXTSource, FXTConfig

fxt_source = FXTSource(
    name="example-source", ra_deg=123.45, dec_deg=-12.3,
    trigger_time="2000-01-01T00:00:00", nh_galactic_1e22=0.1,
)
fxt_cfg = FXTConfig()
fxt_cfg.fit_all.default_z = 0.5
fxt_job = client.submit(fxt_source, config=fxt_cfg)
```

### 覆盖 EFXT beta 的分析配置

`submit()`、`submit_wxt()` 与 `submit_fxt()` 支持传入对应的 EFXT 配置对象。客户端只发送与本地对象默认值不同的设置。未提交的项采用服务端快照的默认值。

同一任务只使用 `config` 和 `config_overrides` 中的一项。以下示例也适用于通过 `parameters()` 构造的源。键名和嵌套结构与部署快照的 `WXTConfig` 或 `FXTConfig` 一致。

```python
wxt_job = client.submit_wxt(
    wxt_source,
    config_overrides={"timing": {"rebin": {"sn_threshold": 4.0}}},
)
fxt_job = client.submit_fxt(
    fxt_source,
    config_overrides={"fit_all": {"default_z": 0.5}},
)
```

配置值使用 JSON 可表示的类型，路径填写服务端运行环境中的字符串。任务输出目录由 runner 设置。FXT 凭据使用客户端的独立字段，pile-up 复核由 `review_pileup` 参数控制。服务器需要部署匹配的 runner 和 beta 快照，旧版快照会拒绝配置覆盖。WXT 后端默认选取与部署快照匹配的 Python 环境，普通用户无需指定解释器。

### 查询默认配置与任务配置

用 `--remote` 查看服务器当前部署版本的默认配置。用 `--job` 和任务 UUID 查看这次分析保存的配置。两个命令都使用对应服务器的 SSH 配置，只读访问，无需在本地安装 EFXT。省略这两个选项时查看本地已安装版本的默认值。

```bash
python -m eptools config wxt --remote
python -m eptools config wxt --remote timing.rebin.sn_threshold
python -m eptools config fxt --remote fit_all --names
python -m eptools config wxt --job "$JOB_ID"
python -m eptools config wxt --job "$JOB_ID" timing.rebin.sn_threshold
python -m eptools config fxt --job "$JOB_ID" fit_all.default_z
```

将 `JOB_ID` 设为对应仪器的任务 UUID。参数名采用点号路径。省略参数名会列出全部名称和值，`--names` 只列名称，`--json` 输出 JSON。旧版 FXT 的 `fit_all.DEFAULT_Z` 也可写成 `fit_all.default_z`。

在 Python 中直接取字典或单个值。以下示例使用已配置的客户端和 WXT 任务。

```python
defaults = client.config("wxt")
threshold = client.config("wxt", "timing.rebin.sn_threshold")
used = client.config("wxt", "timing.rebin.sn_threshold", job_id=job.job_id)
settings = job.config()
print(job.config("execution.num_procs"))
```

新版部署将默认值保存为 `defaults.json`。运行时会在合并默认值、任务覆盖和运行目录后写入 `artifacts/provenance/config.json`。WXT 区域审核后续跑会更新为分析阶段的配置，FXT 批准后沿用初次保存的配置。查询返回配置参数，拟合值和按源推导的量见各自的分析产物。凭据始终遮蔽。

旧版从部署的 `config.json` 和任务的 `work/wxt.config.json` 或 `work/fxt.config.json` 读取。任务尚未生成配置或旧记录只有覆盖项时，查询会提示缺少完整配置。若希望显式提交与本地默认值相同的值，可使用 `config_overrides`。

## 1. 当前能力与边界

`eptools` 在本地提供一个 `EPPipelineClient`，通过 SSH 将单个源的参数发送到服务器，运行现有 WXT 或 FXT pipeline，并同步结果。它不改写两套 pipeline 的科学算法。

默认路由：

| Pipeline | SSH 名称 | 服务端环境 |
|---|---|---|
| WXT | `epserver` | 初始化 WXTDAS |
| FXT | `server` | Docker 镜像 `ep-fxt-pipeline:v2.0-eptatools-0.5.0`，基于 `fxtsoft:v2.0` 并配套 CALDB v2.0 |

每个任务只处理一个源，并拥有独立 UUID、工作目录、日志、状态文件和结果清单。FXT 的 Level-1 原始下载默认不随最终结果同步；如确有需要，传入 `options={"include_raw": True}`。

升级后请重启 Notebook 内核。0.4.0 客户端的 runner 校验会拒绝向新版部署提交。管理员负责配置服务器的读写权限和共享快照。普通用户提交时读取 `CURRENT`，任务保存在各自的目录。

WXT 自主后随需要转动前、转动后两个不同的观测号。服务器根据观测号从 Level-1 寻找并校准原始 `sl_uf.evt`。旧版快照的转动后观测须包含 CMOS14 和 CMOS37。

## 2. 安装和 SSH 配置

```bash
python -m pip install --upgrade eptatools
```

Python 中用 `import eptools`。从源码安装时，可在仓库根目录运行 `python -m pip install -e .`。

在 `~/.ssh/config` 使用私下发放的地址和端口，每台主机可有自己的用户名和密钥。

```text
Host epserver
  HostName <WXT 服务器地址>
  Port <WXT SSH 端口>
  User <WXT SSH 用户名>

Host server
  HostName <FXT 服务器地址>
  Port <FXT SSH 端口>
  User <FXT SSH 用户名>
```

一个客户端可以用两套 SSH 凭据。通过 `HostProfile` 按服务器分别输入：

```python
from getpass import getpass
from eptools import EPPipelineClient, HostProfile

client = EPPipelineClient(
    hosts={
        "wxt": HostProfile(
            alias="epserver",
            username=input("WXT 服务器用户名："),
            password=getpass("WXT 服务器密码："),
        ),
        "fxt": HostProfile(
            alias="server",
            username=input("FXT 服务器用户名："),
            password=getpass("FXT 服务器密码："),
        ),
    },
    ep_username=getpass("EP 数据中心用户名："),
    ep_password=getpass("EP 数据中心密码："),
)
```

管理员完成共享部署后，在运行客户端的环境中安装 `eptatools`、配置 SSH 登录并提供源参数。FXT 下载时再提供 EP 数据中心账号密码。

如果两台服务器使用相同账号、密码或密钥，也可以使用简写：

```python
client = EPPipelineClient(
    ssh_username=input("SSH 用户名："),
    ssh_password=getpass("SSH 密码："),
    ep_username=getpass("EP 数据中心用户名："),
    ep_password=getpass("EP 数据中心密码："),
)
```

SSH 密钥与密码用于登录服务器。`ep_username`、`ep_password` 只用于 FXT 数据中心下载。不要把真实密码写进脚本、Notebook、Git 或任务参数文件。建议在运行时通过 `getpass` 或密码管理器传入。

## 3. 通用任务生命周期

```python
job = client.submit_fxt(source)
print(job.job_id)

state = job.wait(timeout=3600)
print(state)
```

`wait()` 会在以下状态返回：

| 状态 | 含义 | 下一步 |
|---|---|---|
| `awaiting_captcha` | FXT 登录需要验证码 | 下载验证码、调用 `provide_captcha()`，再次 `wait()` |
| `needs_review` | WXT 区域或 FXT pile-up 需要人工审核 | 核对诊断图和建议，按对应任务类型调用 `resume()` |
| `completed` | 完成 | 调用 `download()` |
| `failed` | 失败 | 下载日志并检查 `message`/`error_type` |
| `cancelled` | 已取消 | 不再恢复此任务 |

关闭 Python 后可重新连接：

```python
job = client.attach("任务UUID", pipeline="fxt")
print(job.status())
```

结果默认下载到：

```text
<local_root>/<source_name>/<job_id>/
```

也可指定目录：

```python
job.download("~/eptools-results/example-source/eptools-result")
```

下载依据服务器 `manifest.json` 增量执行；本地已有且 SHA-256 一致的文件不会重复传输。

## 4. WXT：普通指向观测

普通 WXT 任务当前要求恰好一个观测号和一个 CMOS：

```python
from eptools import WXTObservation, WXTSource

source = WXTSource(
    name="example-source",
    observations=[
        WXTObservation(
            obs_id="00000000001",
            cmos_id="32",
            role="pointed",
        )
    ],
    ra=123.45,
    dec=-12.3,
    t0="2000-01-01T00:00:00.000",
    nh_galactic=0.0,
    redshift=None,
)

job = client.submit_wxt(source)
state = job.wait()
if state["state"] == "completed":
    job.download()
```

`t0` 必须是 ISO UTC。若它来自事件而非正式触发时间，应在后续科学结果中保留这一来源说明。

需要强制重跑已有产品时：

```python
job = client.submit_wxt(source, clobber=True)
```

## 5. WXT：自主后随、pre-pointed、slew 和 post-pointed

用户只输入稳定指向观测：

- `pre_pointed`：转动前的指向观测，可有一个或多个 CMOS，但必须属于同一观测号。
- `post_pointed` 表示转动后的指向观测，使用同一观测号。旧版快照要求 CMOS14 和 CMOS37。
- slew：不单独输入。服务器自动搜索 pre/after 观测号对应的 Level-1 `sl_uf.evt` 和 attitude 文件。

使用显式角色时，服务端先排列转动前观测，再排列转动后观测，beta 保留每一组内的输入顺序。通过 `obs_id` 和 `cmos_id` 列表输入时，第一组观测号视为转动前。请显式传入 `auto_obs=True`。

```python
source = WXTSource(
    name="example-source",
    observations=[
        WXTObservation("00000000002", "37", role="post_pointed"),
        WXTObservation("00000000001", "32", role="pre_pointed"),
        WXTObservation("00000000002", "14", role="post_pointed"),
    ],
    ra=123.45,
    dec=-12.3,
    t0="2000-01-01T00:00:00.000",
    auto_obs=True,
)

job = client.submit_wxt(source)
```

兼容旧名称 `pre_slew`、`post_slew`，但新代码应使用 `pre_pointed`、`post_pointed`，因为每个 pre/after 观测还会同时贡献 `po_uf.evt`，真正的 slew 事件由程序另外发现。

服务端会：

1. 分别运行 pre/after 的常规 WXT 重处理。
2. 从 Level-1 取得并校准 `sl_uf.evt`。
3. 合并 pre-pointed、slew 和 post-pointed 事件与姿态。
4. 生成 `merge_cl.evt`。
5. 用积分和分时 ARF 修正 slew 期间变化的响应，排除长响应缺口。
6. 生成光变、持续时间和分段能谱产品。

自主后随任务应使用管理员确认的处理版本和观测布局。

## 6. WXT：先审核背景区域

```python
job = client.submit_wxt(source, review_regions=True)
state = job.wait()

if state["state"] == "needs_review":
    review_dir = job.download()
    # 查看 review_dir/artifacts/results/images 下的 PDF
    # 生成或修改 DS9 FK5 背景区域后恢复
    job.resume("/path/to/example-source_back_user.reg")
    state = job.wait()

if state["state"] == "completed":
    job.download()
```

审核文件必须是针对该任务源坐标和图像确认过的 DS9 FK5 区域。恢复后仍应核对最终 `alpha`、PHA 的 `BACKSCAL` 及 ARF/RMF 引用。

## 7. FXT：普通源和自动 pile-up 判断

FXT 查询数据中心需要源名、坐标和 T0。beta 光谱拟合需要提供银河系吸收柱密度。红移的回退值由 EFXT 配置决定。

```python
from eptools import FXTSource

source = FXTSource(
    name="example-source",
    ra=123.456,
    dec=-12.34,
    t0="2000-01-01T00:00:00.000",
    nh_galactic=0.0,   # 单位为 10^22 cm^-2
    redshift=None,
)

job = client.submit_fxt(source, review_pileup="if_bright")
state = job.wait()
```

`review_pileup`：

| 值 | 行为 |
|---|---|
| `if_bright` | 默认，有区域调整建议时暂停 |
| `always` | 总是在 `check_pileup` 后暂停 |
| `never` | 不暂停；仅适用于已经验证审核规则的批处理 |

## 8. FXT 登录与验证码

交互发生在运行客户端的电脑上。登录成功会自动继续。只有数据中心要求验证码时才会提示输入。服务器对每张图片最多等待 300 秒，过期后任务进入 `failed`。最终结果不含账号密码、验证码和浏览器登录状态。

| 客户端运行位置 | 查看和输入方式 |
|---|---|
| 自己的电脑 | 在本机配置两台处理服务器的 SSH 连接。桌面终端尝试打开图片，也会显示临时 PNG 的路径。 |
| 通过 SSH 登录的远程电脑 | 在该电脑配置到处理服务器的 SSH 连接。使用交互终端或 `ssh -t`，图片在当前终端中显示，无需访问远程桌面。请勿将密码写进命令。 |
| VS Code 本地或 Remote‑SSH 中的 Jupyter | 在 Notebook 右上角选择装有 `eptatools` 的 Python 内核。图片在当前单元格输出，账号、密码和验证码由 VS Code 的输入框接收。 |
| 浏览器中的远程 Jupyter | 图片和输入框在当前浏览器中显示。请使用可信的 HTTPS 连接或 SSH 隧道。 |
| 无终端的后台脚本 | `wait()` 和 `wait(ask_captcha=True)` 遇到验证时返回 `awaiting_captcha`，可在交互会话中按 ID 接回。 |

本地和远程 Notebook 使用相同代码。处理服务器的 SSH 配置要放在运行 Python 内核的电脑上，下载结果也保存在该电脑。可用 `import socket, sys` 和 `print(socket.gethostname(), sys.executable)` 确认。使用 VS Code Remote‑SSH 连接台式机时，如果选用了台式机的内核，则台式机应能通过 SSH 连接处理服务器。验证码以图片内容传到编辑器，无需打开台式机的图形界面。参见 [VS Code 的 Jupyter 指南](https://code.visualstudio.com/docs/datascience/jupyter-notebooks) 和 [Jupyter 输入协议](https://jupyter-client.readthedocs.io/en/stable/messaging.html#messages-on-the-stdin-router-dealer-channel)。

使用 SSH 密钥时，可在第一个单元格提交上节的 `source`。EP 账号和密码只在提交时需要。提交后可清空客户端的 EP 登录字段，记录任务 ID 以便重新连接。

```python
from getpass import getpass
from eptools import EPPipelineClient

client = EPPipelineClient(
    ep_username=getpass("EP 数据中心用户名："),
    ep_password=getpass("EP 数据中心密码："),
)
try:
    job = client.submit(source)
finally:
    client.ep_username = client.ep_password = None
print(job.job_id)
```

在第二个单元格等待。提交成功后，只重跑这个单元格即可继续等待。

```python
state = job.wait(ask_captcha=True)
```

断线、换电脑或后台作业需要人工验证时，使用同一处理服务器和 SSH 账号重新连接已有任务。只在一个会话中回答当前验证码，无需重复提交。

```python
job = EPPipelineClient().attach(input("任务 ID：").strip(), pipeline="fxt")
state = job.wait(ask_captcha=True)
```

SSH 终端使用 Pillow 将 PNG 显示为彩色字符，设置 `NO_COLOR` 可使用灰度字符。图像太小时可放大终端后从另一交互会话重新连接，或在当前提示等待期间查看临时 PNG。自动提示结束后删除临时图片。共享终端和 Notebook 可能保留屏幕内容，请避免将验证码画面保存到日志或公开输出。

也可以传入接收临时 PNG 路径并返回用户输入的回调。默认 `job.wait()` 保留非交互行为。下例适用于手动处理，手动下载的图片由调用方自行清理。

```python
state = job.wait()
while state["state"] == "awaiting_captcha":
    folder = job.download()
    challenge = state.get("challenge_id")
    print(folder / "artifacts/captcha" / (challenge + ".png") if challenge else folder)
    job.provide_captcha(getpass("验证码："), challenge_id=challenge)
    state = job.wait()
```

## 9. FXT 堆积复核与续跑

```python
state = job.wait(ask_captcha=True)
if state["state"] == "needs_review":
    review_dir = job.download()
    print(review_dir / "artifacts/beta-result.json")
    print(review_dir / "artifacts/data/pileup_check")
```

按观测号、探测器和版本检查报告中的建议半径及诊断图。确认后运行以下代码。beta 使用保存的复核记录和配置直接续跑。

```python
job.resume()
state = job.wait()
if state["state"] == "completed":
    print(job.download())
```

旧任务如使用 CSV 审核，核对 `artifacts/review/obs_with_bright_source.csv` 中的观测身份后，调用 `job.resume(str(checked_csv))`。已有任务仍可通过 `client.attach(job_id, pipeline="fxt")` 重新连接。

## 10. 部署、失败和安全检查

共享目录管理员在首次使用或发布新版本时显式部署 runner 和 pipeline 快照。只需在 `local_pipeline_roots` 提供本次部署对应的仓库路径。普通提交每次读取服务器的 `CURRENT`。

```python
maintainer = EPPipelineClient(
    local_pipeline_roots={
        "wxt": input("本地 WXT 仓库路径："),
        "fxt": input("本地 FXT 仓库路径："),
    },
)
print(maintainer.deploy(("wxt", "fxt")))
```

使用干净的上游 beta 检出目录。部署先校验归档，在同一文件系统准备只读快照和按内容区分的启动脚本，再持锁切换 `CURRENT` 和脚本入口。只给维护账号共享软件目录的写权限，普通用户可读和执行。每个 SSH 用户在任务根目录下有独立的私有子目录。请保留旧快照、启动脚本和镜像，已有任务续跑时需要使用它们。

WXT 管理员需在软件目录的 `envs/wxt-<revision>/bin/python` 提供 Python 3.10 或更新版本，安装上游包依赖和 WXTDAS 的 `wxtdetect` 需要的 `pyregion`、`scipy`、`pytz`。找不到该环境时使用已初始化 WXTDAS 的 `python3`。也可通过 `wxt_python` 指定服务器解释器。WXTDAS 和 CALDB 单独提供。任务独立设置可写的 HOME、缓存、临时目录和 XSELECT 历史目录。

检查 WXTDAS 时要实际运行一次 `wxtdetect`。旧版绘图程序如同时传入 `LogNorm()` 和 `vmin/vmax`，新版 Matplotlib 会拒绝绘图。可在独立环境中为该程序配置兼容副本，保留原限值并使用 `norm="log"`。请保留原安装和校验记录。为避免 XSELECT 路径过长，后端会在用户私有任务目录下创建短临时路径，用完即清理。

FXT 管理员需在 `server` 上先构建派生镜像，再部署配套的 runner。通过仓库根目录运行以下构建命令。

```bash
docker build -f docker/fxt-pipeline.Dockerfile -t ep-fxt-pipeline:v2.0-eptatools-0.5.0 docker
```

镜像基于 `fxtsoft:v2.0`，启动时加载 HEASoft。部署时使用配套的只读 CALDB。 [EP-FXT 版本说明](https://epfxt.ihep.ac.cn/ftl/das/latest)

如果构建节点无法访问 GitHub Raw，可将同版本的 `xsect_tbabs_wilm.npz` 放在 Docker 构建上下文根目录。Dockerfile 优先读取该文件并校验 SHA‑256。默认使用 BaySpec 0.3.13 的截面表。 [BaySpec 0.3.13 截面表](https://github.com/jyangch/bayspec/blob/acedf0503fd91fe06c29009a4a46f36f25652a31/bayspec/docs/xsect/xsect_tbabs_wilm.npz)

任务失败时：

```python
state = job.status()
print(state.get("message"), state.get("error_type"))
logs = job.download("/tmp/eptools-failed-job")
```

宣布结果完成前至少检查：

- WXT：`rerun.out`、事件覆盖、GTI、区域与 `alpha`、时变 ARF、PHA 的 `BACKFILE/RESPFILE/ANCRFILE/BACKSCAL`。
- FXT：11 个阶段的预期交接产品、pile-up 审核结果、FXTA/FXTB 响应、拟合状态、红移来源以及 detection/upper-limit 标志。
- 通用：`status.json` 为 `completed`、`manifest.json` 校验通过、配置快照不含密码。
