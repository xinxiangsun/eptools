# 可复用函数

| 函数 | 路径 | 用途 | 已泛化到 JinWu |
| --- | --- | --- | --- |
| `EPPipelineClient.parameters()` | `src/eptools/client.py` | 将源参数和 WXT 观测字典转换为已验证的任务输入 | 否 |
| `EPPipelineClient.status()` | `src/eptools/client.py` | 通过任务对象或任务 ID 查询远端状态 | 否 |
| `EPPipelineClient.download()` | `src/eptools/client.py` | 通过任务对象或任务 ID 将已列入清单的文件同步到本机 | 否 |
| `EPPipelineClient.config()` | `src/eptools/client.py` | 读取当前部署或指定任务的配置，支持按点号路径取值 | 否 |
| `PipelineJob.config()` | `src/eptools/job.py` | 从已有的任务对象查询该次分析使用的配置 | 否 |
| `EPPipelineClient.submit()` / `_client_source()` | `src/eptools/client.py` | 接收 eptools 或 EFXT beta 单源对象和可选配置，统一任务输入 | 否 |
| `_launcher_files()` / `_activate_snapshot()` | `src/eptools/client.py` | 校验并切换只读快照，固定任务启动脚本 | 否 |
| `PipelineJob.wait()` / `PipelineJob.provide_captcha()` | `src/eptools/job.py` | 交互式等待、按挑战标识校验并回填验证码 | 否 |
| `current_revision()` / `read_defaults()` / `read_job()` / `select()` / `describe()` | `src/eptools/config.py` | 读取和展示服务端默认配置及任务生效配置 | 否 |
| `_terminal_image()` | `src/eptools/job.py` | 在 SSH 终端内按可用行列显示验证图片，支持彩色和纯文本终端 | 否 |
