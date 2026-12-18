# eptatools 文档

用 Python 提交 Einstein Probe 的 WXT 和 FXT 数据处理任务、查询状态并下载产物。

```bash
python -m pip install --upgrade eptatools
```

服务端切换到 EFXT beta 后，请先升级到 0.5.0，在 Notebook 中重启内核。可从 [Notebook 示例](https://github.com/xinxiangsun/eptools/blob/v0.5.0/examples/quickstart.ipynb) 开始。普通用户使用客户端和字典参数即可。原生源对象和配置对象需要本机已安装对应的 EFXT beta 包。

Python 中使用 `from eptools import EPPipelineClient`。开始前，请向管理员获取 SSH 配置和服务器账号。

```{toctree}
:maxdepth: 2

USAGE
```
