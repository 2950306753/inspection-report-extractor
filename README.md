# 城市基础设施定检报告信息提取与问答系统

自动从城市桥梁定期检测报告（`.docx` / `.doc`）中提取结构化信息，生成规范的三表信息提取文档（简要信息、建议明细、病害列表），并支持面向报告的问答。硬字段用正则规则精确抽取，软字段由大语言模型归纳生成，无需训练或微调模型。

## 功能

| 能力 | 说明 |
|---|---|
| 批量信息提取 | 输入一个报告目录，逐份生成同名的三表 `.docx` 文档 |
| 规则 + 模型混合 | 评分、等级、桥名、日期、病害等硬字段走规则；结论、风险点、趋势、建议走 LLM |
| 断点续跑 | 每处理完一份即原子写入 checkpoint，中断后重跑自动跳过已完成部分 |
| 离线导出 | 已有 checkpoint 时无需解析原文、不调用模型，秒级重新导出文档 |
| 结构校验 | 检查生成文档的表头、列数与计数一致性 |
| 报告问答 | `code/qa/` 提供基于规则与 LLM 的报告内容问答 |

## 安装

**环境要求**：Python 3.10 及以上（推荐 3.13）；Windows 系统（转换老版 `.doc` 需要 pywin32 调用 Word COM）；需安装 Microsoft Word 或兼容组件。

```bash
# 进入项目目录后安装依赖
pip install -r 配置/requirements.txt
```

## 快速开始

把待处理的定检报告（`.docx` / `.doc`）放进任意目录，例如 `reports/`。

**不配密钥先跑通（规则模式）**：只抽硬字段与病害表，软字段留空，不产生模型费用。

```bash
py -3.13 -m code.predict --input "reports" --output "output_rules" --cache "cache_rules.json" --rules-only
```

**配置密钥后跑完整模式**：生成全部字段与跨期对比列。

```bash
# Linux / macOS / Git Bash
export LLM_API_KEY="你的密钥"
export LLM_BASE_URL="https://api.deepseek.com/v1"
export LLM_MODEL="deepseek-v4-flash"

py -3.13 -m code.predict --input "reports" --output "output" --cache "cache.json"
```

Windows CMD 请用 `set LLM_API_KEY=你的密钥` 设置环境变量（每次新开终端都要重新设置）。

运行结束后，`output/` 下会出现与每份输入报告**同名**的 `.docx` 文件。`--cache` 指定的 JSON 记录已完成的进度，可断点续跑。

> 注意：`--output` 目录不能与输入报告目录相同，否则会阻止运行以防覆盖原始报告；规则模式建议使用独立的 `--cache`，避免把规则结果混入正式模型的续跑缓存。

## 常用用法

### 断点续跑

处理大量报告时若中途中断（网络、额度、手动停止），直接重跑同一条命令即可，已完成的份自动跳过：

```bash
py -3.13 -m code.predict --input "reports" --output "output" --cache "cache.json"
```

### 从缓存离线重新导出

不想重新解析或调用模型，只把已有 checkpoint 重新导出成 `.docx`：

```bash
py -3.13 -m code.predict --cache "cache.json" --output "output" --export-only
```

### 处理单份报告

`--input` 既可以传目录，也可以传单个文件路径：

```bash
py -3.13 -m code.predict --input "reports/某座桥检测报告.docx" --output "output" --cache "cache.json"
```

### 结构检查

校验生成文档的三表列数、表头与计数一致性：

```bash
py -3.13 -B 脚本/check_result_docs.py --result-dir "output" --reports-dir "reports"
```

### 辅助脚本

| 脚本 | 用途 |
|---|---|
| `脚本/check_result_docs.py` | 检查输出文档结构（三表列数、表头、计数一致性） |
| `脚本/run_baseline.py` | 在 30 份冻结标注样本上跑预测与评测（`--eval-only` 只评测） |
| `脚本/confusion_report.py` | 跨期三列（是否新增/上一次定检状态/发展程度）错配分析 |
| `脚本/package_finals.py` | 按白名单组织并打包结果（含密钥扫描、递增另存） |
| `脚本/apply_final_w1.py` | 将 `数据/final_w1_outputs/` 的产出应用到指定 checkpoint |
| `脚本/final_digest.py` | 汇总渲染输入摘要 |
| `脚本/gen_result_docs.py` | 兼容旧命令的导出入口 |

## 配置

所有配置通过环境变量覆盖 `code/config.py` 中的默认值，密钥不要写进任何文件：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `LLM_API_KEY` | 空（必填，完整模式） | 模型服务 API 密钥 |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI 兼容接口地址 |
| `LLM_MODEL` | `deepseek-v4-flash` | 模型名称 |
| `LLM_TEMPERATURE` | `0` | 采样温度 |
| `LLM_MAX_TOKENS` | `32768` | 单次输出上限；推理型模型思考链长，建议调大（如 `65536`） |
| `LLM_TIMEOUT` | `300` | 单次请求超时（秒） |
| `LLM_RETRY` | `3` | 网络抖动/限流时的重试次数 |
| `LLM_CONCURRENCY` | `24` | 并发请求数 |
| `EMB_API_KEY` | 同 `LLM_API_KEY` | 嵌入接口密钥（可选） |
| `EMB_MODEL` | `text-embedding-v4` | 嵌入模型（可选） |

任何 OpenAI 兼容接口（DeepSeek、通义、智谱、Moonshot 等）都可通过 `LLM_BASE_URL` + `LLM_MODEL` 接入。

## 输出说明

每份报告生成一份同名 `.docx`，包含三张表：

1. **简要信息**：表头为 `字段 / 示例 / 说明`，含桥梁名称、报告日期、本次与上一次评分/等级等硬字段，以及总体结论、主要风险点、病害发展趋势与具体说明等软字段。
2. **建议明细**：`序号 / 建议类别 / 建议内容 / 病害部位`。
3. **病害列表**：`序号 / 病害部位 / 病害类型 / 病害描述 / 是否新增 / 上一次定检状态 / 发展程度`。

## 目录结构

```
.
├── code/            # 核心代码（predict.py 为统一入口；parser/extractor/knowledge/output/utils/qa）
├── 脚本/             # 运行与校验脚本
├── 配置/             # requirements.txt 依赖清单
├── design/          # 方案设计文档
├── 文档/             # 补充运行说明
└── README.md
```

数据集（`训练集/`、`测试集/`、`cache/`、`数据/`、`result/`）及打包产物不随代码仓库分发，运行时自行放到对应目录或通过上述参数指定路径。

## 常见问题

**Q：报 `Free quota exhausted` 或额度错误？**
A：环境变量未正确传入。在 bash 中必须用 `export`，且每个新终端都要重新设置；确认 `LLM_API_KEY` 有效。

**Q：LLM 生成结果为空？**
A：多为 `LLM_MAX_TOKENS` 太小，推理型模型的思考链占满额度导致答案为空。调大到 `65536` 后重跑（缓存会自动跳过已成功的份）。

**Q：`--rules-only` 和完整模式能共用同一个 `--cache` 吗？**
A：不能。规则模式结果缺少软字段，会污染正式续跑缓存，请使用独立缓存文件。

**Q：输出文档结构校验失败？**
A：确认三表表头存在（简要信息表为 `字段 / 示例 / 说明`）、输出文件名与输入报告同名且不带额外后缀。

**Q：报错「输出会覆盖原始报告」？**
A：`--output` 不能与 `--input` 指向同一目录，换成独立输出目录即可。
