# 回归样品

公开清单使用合成作品号和文件名，音频地址留空。将有权使用的样品放在本机
`work/samples/<作品号>/`，并在 `_meta/samples.local.json` 记录轨名、题材和时长。
各程序优先读取同名 `.local.json`，本机样品和覆盖文件不进入版本库。

| 示例文件 | 用途 |
| --- | --- |
| `_meta/samples.json` | 轨名、时长、题材与检查点 |
| `_meta/download_plan.json` | 空地址的清单模板 |
| `_meta/asr_keywords.json` | 已知日语词的命中检查 |
| `_meta/probes.json` | 字幕质量探针 |
| `_meta/value.json` | 回归统计模板 |

可用短轨覆盖轻声、环境音、说话人切换、独白、数字和不同断句方式。
在 `work/` 目录执行：

```sh
python scripts/selfcheck.py --asr
python scripts/selfcheck.py
```
