# eptools 使用手册

## 四步提交和取回结果

安装 `eptools` 并配置 SSH 后，只需使用 `EPPipelineClient`。以下示例使用虚构源和观测参数。提交时请换成实际值。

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
| FXT | `name`、`best_ra`、`best_dec`、`T0` | `nH_Galactic`、`z`、`auto_obs` |

WXT 的 `obs_id` 和 `cmos_id` 可传等长列表；自主后随的源表按转动前、转动后的顺序排列，后两项仍须符合现有 CMOS14/37 约定。`auto_obs` 留空按普通观测处理。FXT 的 `nH_Galactic` 留空会原样传入源表，EFXT 在光谱拟合时采用 `0.0`；`z` 留空时采用该快照的拟合配置。FXT 数据中心凭据通过构造客户端时的 `ep_username`、`ep_password` 提供。

重新打开 Python 后，可通过 `client.status(job_id, pipeline="wxt")` 和 `client.download(job_id, pipeline="wxt")` 继续。需要验证码或人工审核时，使用本手册相应章节的任务操作。

## 1. 当前能力与边界

`eptools` 在本地提供一个 `EPPipelineClient`，通过 SSH 将单个源的参数发送到服务器，运行现有 WXT 或 FXT pipeline，并同步结果。它不改写两套 pipeline 的科学算法。

默认路由：

| Pipeline | SSH 名称 | 服务端环境 |
|---|---|---|
| WXT | `epserver` | 初始化 WXTDAS |
| FXT | `server` | Docker 镜像 `ep-fxt-pipeline:v2.0`，基于 `fxtsoft:v2.0` 并配套 CALDB v2.0 |

每个任务只处理一个源，并拥有独立 UUID、工作目录、日志、状态文件和结果清单。FXT 的 Level-1 原始下载默认不随最终结果同步；如确有需要，传入 `options={"include_raw": True}`。

管理员负责配置服务器的读写权限和共享快照。普通用户提交时读取 `CURRENT`，任务保存在各自的目录。

当前 WXT 自主后随适配器仍受旧 pipeline 限制：after 指向必须是同一个观测号的 CMOS14 和 CMOS37。原始 `sl_uf.evt` 不作为用户参数输入，而是由服务器根据 pre/after 观测号从 Level-1 自动寻找并校准。

## 2. 安装和 SSH 配置

```bash
python -m pip install eptatools
```

Python 中用 `import eptools`。从源码安装时，可在仓库根目录运行 `python -m pip install -e .`。

在 `~/.ssh/config` 使用私下发放的地址和端口，每台主机可有自己的用户名和密钥。

```sshconfig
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
    ep_username=input("EP 数据中心用户名："),
    ep_password=getpass("EP 数据中心密码："),
)
```

以上就是普通用户的配置方式；只要管理员已经完成共享部署，本地只需要安装 `eptools`、配置 SSH 登录和提供源参数。FXT 下载时再提供 EP 数据中心账号密码。

如果两台服务器使用相同账号、密码或密钥，也可以使用简写：

```python
client = EPPipelineClient(
    ssh_username=input("SSH 用户名："),
    ssh_password=getpass("SSH 密码："),
    ep_username=input("EP 数据中心用户名："),
    ep_password=getpass("EP 数据中心密码："),
)
```

SSH 密钥与密码用于登录服务器；`ep_username`、`ep_password` 只用于 FXT 数据中心下载。不要把真实密码写进脚本、Notebook、Git 或任务参数文件。建议在运行时通过 `getpass` 或密码管理器传入。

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
| `needs_review` | WXT 区域或 FXT pile-up 需要人工审核 | 下载诊断文件、编辑审核文件、调用 `resume()` |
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
- `post_pointed`：转动后的指向观测；当前旧 pipeline 必须正好是同一观测号的 CMOS14 和 CMOS37。
- slew：不单独输入。服务器自动搜索 pre/after 观测号对应的 Level-1 `sl_uf.evt` 和 attitude 文件。

example-source 示例；输入顺序可以任意，服务端会固定转换为 pre → after CMOS14 → after CMOS37：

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

FXT 查询数据中心需要源名、坐标和 T0。银河系吸收和红移可以缺失，拟合结果受 EFXT 回退值和配置影响。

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
| `if_bright` | 默认；亮源表非空时暂停，否则自动继续 |
| `always` | 总是在 `check_pileup` 后暂停 |
| `never` | 不暂停；仅适用于已经验证审核规则的批处理 |

## 8. FXT：验证码

```python
state = job.wait()
if state["state"] == "awaiting_captcha":
    path = job.download("~/eptools-results/example-source/captcha")
    # 查看 path/artifacts/captcha/ 中最新的 PNG
    job.provide_captcha(input("验证码："))
    state = job.wait()
```

验证码文件会在服务端读取后删除。验证码失败时可能再次进入 `awaiting_captcha`，重复下载最新图片并提交即可。

## 9. FXT：pile-up 审核和恢复

```python
state = job.wait()
if state["state"] == "needs_review":
    review_dir = job.download()
    # 查看 artifacts/review/pileup_check/
    # 编辑 artifacts/review/obs_with_bright_source.csv
    checked_csv = review_dir / "artifacts/review/obs_with_bright_source.csv"
    job.resume(str(checked_csv))
    state = job.wait()

if state["state"] == "completed":
    job.download()
```

审核 CSV 中的对象必须由稳定观测身份识别；不要仅根据易变化的行号判断。恢复后 pipeline 从亮源区域阶段继续，重新生成必要的圆形/环形区域及响应。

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

部署写入版本化快照和 `CURRENT` 标记。WXT 依赖应与服务器使用的 Python ABI 匹配，运行目录和依赖位置由管理员提供。

FXT 管理员需在 `server` 上先构建派生镜像，再部署配套的 runner。通过仓库根目录运行以下构建命令。

```bash
docker build -f docker/fxt-pipeline.Dockerfile -t ep-fxt-pipeline:v2.0 docker
```

镜像基于 `fxtsoft:v2.0`，启动时加载 HEASoft。部署时使用配套的只读 CALDB。 [EP-FXT 版本说明](https://epfxt.ihep.ac.cn/ftl/das/latest)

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
