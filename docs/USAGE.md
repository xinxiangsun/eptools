# eptools 使用手册

## 四步提交和取回结果

安装 `eptools` 并配置 SSH 后，只需使用 `EPPipelineClient`。以下是一个 WXT 定点观测示例。

```python
from getpass import getpass
from eptools import EPPipelineClient

client = EPPipelineClient(input("服务器用户名："), getpass("服务器密码："))

# 1. 输入参数
params = client.parameters(
    "wxt",
    name="EP260809a",
    obs_id=["06800001692"], cmos_id=["32"],
    ra=328.573, dec=17.607, T0_GCN="2026-08-09T00:38:21.800",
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
    print(client.download(job, "~/eptools-results/EP260809a"))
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
| WXT | `epserver` | 登录 shell 中运行 `epwxtinit` |
| FXT | `server` | Docker 镜像 `ep-fxt-pipeline:v2.0`，基于 `fxtsoft:v2.0` 并配套 CALDB v2.0 |

每个任务只处理一个源，并拥有独立 UUID、工作目录、日志、状态文件和结果清单。FXT 的 Level-1 原始下载默认不随最终结果同步；如确有需要，传入 `options={"include_raw": True}`。

服务端采用“共享程序、私有任务”布局，不依赖任何个人 home：

| 内容 | WXT (`epserver`) | FXT (`server`) |
|---|---|---|
| runner 与 pipeline 快照 | `/mnt/eptools/software` | `/NFS/ep-pipeline/software/eptools` |
| 任务根目录 | `/mnt/eptools/jobs/<SSH用户名>` | `/NFS/ep-pipeline/jobs/<SSH用户名>` |

共享 runner、WXT 初始化脚本和 pipeline 快照对服务器用户只读；每个用户自己的任务目录固定为 `0700`。默认 `auto_deploy=False`，普通用户只复用管理员选定的 `CURRENT` 版本，不需要在本地克隆两套 pipeline，也不能意外覆盖共享程序。

服务器账号还必须具备对应的系统权限：WXT 用户属于 `epdata_pipeline` 组，FXT 用户属于 `docker` 组。这里的组权限由服务器管理员配置，不应由客户端尝试提升。

在 `epserver` 上，部署、建目录和提交测试任务等写操作须事先获得用户批准。`/mnt/epdata_pipeline` 整棵目录禁止改动，WXT 从那里读取观测数据。创建和部署 `/mnt/eptools` 后，新提交和 `attach()` 默认查询新任务目录，历史任务留在原目录。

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
    ssh_username="xxsun",
    ssh_password="服务器密码",       # 使用密钥时可省略
    ssh_key="~/.ssh/id_ed25519",    # 使用密码时可省略
    ep_username="EP数据中心账号",
    ep_password="EP数据中心密码",
)
```

SSH 密钥与密码用于登录服务器；`ep_username`、`ep_password` 只用于 FXT 数据中心下载。不要把真实密码写进脚本、Notebook、Git 或任务参数文件。建议在运行时通过 `getpass` 或密码管理器传入。

### 远端科研 Python 环境

`epserver` 上手动初始化用 `epwxtinit`。通过非交互 SSH 执行时，先加载服务端共享的 `bin/wxt-init.sh`，再通过所选 Conda 环境调用 Python。初始化脚本会提供 HEASoft 和 PyXspec 所需的环境变量，Python 版本由 Conda 环境决定。

以 `xxsun@epserver` 为例，以下命令只检查 Python 和 PyXspec，无需提交数据处理任务。

```bash
source /mnt/eptools/software/bin/wxt-init.sh && \
  conda run -n fxtpipe python -c 'import sys, xspec; print(sys.version.split()[0]); print(xspec.Xset.version)'
```

远端原生科研任务的接入设计将 `conda_env` 作为每个服务器账号的可选配置，支持远端环境名或绝对前缀。`fxtpipe` 是上述账号的实测配置值。若非交互 shell 找不到 Conda，配置还应允许指定远端 Conda 可执行文件的绝对路径。预检与任务须采用同一初始化顺序，并在提交前暴露找不到环境、Python 版本不满足要求或依赖无法导入的问题。

当前 `HostProfile` 尚未接入这些字段。`submit_fxt()` 仍使用 FXT 服务器上的容器及其 Python，宿主机 Conda 配置用于在 `epserver` 上直接执行的科研任务。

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
job.download("/home/xinxiang/research/EP260809a/eptools-result")
```

下载依据服务器 `manifest.json` 增量执行；本地已有且 SHA-256 一致的文件不会重复传输。

## 4. WXT：普通指向观测

普通 WXT 任务当前要求恰好一个观测号和一个 CMOS：

```python
from eptools import WXTObservation, WXTSource

source = WXTSource(
    name="EP260809a",
    observations=[
        WXTObservation(
            obs_id="06800001692",
            cmos_id="32",
            role="pointed",
        )
    ],
    ra=328.573,
    dec=17.607,
    t0="2026-08-09T00:38:21.800",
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

EP260809a 示例；输入顺序可以任意，服务端会固定转换为 pre → after CMOS14 → after CMOS37：

```python
source = WXTSource(
    name="EP260809a",
    observations=[
        WXTObservation("01709277768", "37", role="post_pointed"),
        WXTObservation("06800001692", "32", role="pre_pointed"),
        WXTObservation("01709277768", "14", role="post_pointed"),
    ],
    ra=328.573,
    dec=17.607,
    t0="2026-08-09T00:38:21.800",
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

当前旧分支还包含姿态时间减 1.5 秒、after 姿态删除前 485 行、CMOS14/37、Level-1/Level-2/3 固定路径等特定假设。不同布局会在提交前被拒绝，而不是静默套用。

## 6. WXT：先审核背景区域

```python
job = client.submit_wxt(source, review_regions=True)
state = job.wait()

if state["state"] == "needs_review":
    review_dir = job.download()
    # 查看 review_dir/artifacts/results/images 下的 PDF
    # 生成或修改 DS9 FK5 背景区域后恢复
    job.resume("/path/to/EP260809a_back_user.reg")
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
    name="EP260809a",
    ra=328.5792,
    dec=17.6023,
    t0="2026-08-09T00:38:21.800",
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
    path = job.download("/home/xinxiang/research/EP260809a/captcha")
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

部署会写入版本化快照和 `CURRENT` 标记，但不会修改 WXT/FXT 仓库中的科学脚本。WXT 使用共享的 `bin/wxt-init.sh` 初始化 WXTDAS，不再依赖某个账号 `.bashrc` 中的 `epwxtinit` alias。旧参数 `remote_base` 已禁用，传入相对路径或 `/home/...` 会直接报错。

WXT runner 将 `/mnt/eptools/software/python` 加入 WXT 任务的 Python 搜索路径。共享依赖须与服务器实际使用的 Python ABI 匹配。`epserver` 的 Python 3.6 使用 Shapely 1.8.5.post1 的 `cp36m` wheel 和 `dataclasses` 0.8。该目录的设置作用于 WXT 批处理，交互科研所用的 Conda 环境可独立配置。

FXT 管理员需在 `server` 上先构建派生镜像，再部署配套的 runner。通过仓库根目录运行以下构建命令。

```bash
docker build -f docker/fxt-pipeline.Dockerfile -t ep-fxt-pipeline:v2.0 docker
```

镜像基于 `fxtsoft:v2.0`，启动时加载 HEASoft。runner 将服务器上的 `/NFS/CALDB/FXT_CALDB_v2.0` 只读挂载到 `/caldb`。使用旧 `:v1.30` 镜像标签的任务仍配套 v1.30 CALDB，续跑时沿用原任务的镜像设置。 [EP-FXT 版本说明](https://epfxt.ihep.ac.cn/ftl/das/latest)

在 `server` 上，配置了 `epfxtinit` 的账号可用它进入 FXTSoft 基础容器做交互分析。`xxsun` 的别名已确认使用 `fxtsoft:v2.0` 和 CALDB v2.0。自动任务使用派生镜像，以获得数据下载和拟合阶段所需的 Playwright、BaySpec 和 PyMultiNest。

FXT 容器的默认工作目录是 `~/eptatools`。交互容器以 `root` 运行时使用 `/root/eptatools`。自动任务使用私有 `HOME`，将服务器上该任务的 `work/pipeline` 挂载到容器的 `/job/work/home/eptatools`。已有任务可从原来的服务器目录继续运行。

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
