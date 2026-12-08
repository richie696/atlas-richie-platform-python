# Atlas OCR sidecars

部署侧服务，实现 Atlas 平台两个 OCR 客户端约定的 HTTP 协议。它们跑在**模型自己的虚拟环境**里，
因此只用 Python 标准库，不 import 任何 `atlas_richie` 包，也不进 uv workspace。

| 文件 | 协议 | 客户端 |
| --- | --- | --- |
| `paddle_vl_sidecar.py` | `POST /submit` + `GET /tasks/{task_id}` | `atlas_richie.ocr_paddle_vl.PaddleVlOcr` |
| `mineru_sidecar.py` | `POST /upload` + `GET /tasks/{task_id}`（Bearer） | `atlas_richie.ocr_mineru.MineruOcr` |
| `atlas_sidecar_http.py` | 共享任务表与 HTTP 骨架 | — |

## 协议契约（按客户端源码）

两个客户端都走 `ocr_core.sidecar.poll_task`：提交响应必须带非空 `task_id`，任务响应必须带非空
字符串 `state`，`SUCCEEDED` 视为完成，`FAILED`/`CANCELLED` 视为失败，超时抛 deadline 错误。

PaddleOCR-VL 侧：请求体是 JSON `{image(Base64), lang, table_recognition, gpu_pool}`；成功任务可给
有序 `blocks`（每块 `lines`，每行 `text` / `confidence` / `bbox` 点对多边形），或只给页级 `text`
与 `confidence`；`confidence` 必须落在 [0,1]，`error_code` 为 `VLM_OOM` 时客户端按显存不足报错。

MinerU 侧：`multipart/form-data` 的 `file` 字段（文件名 `document.pdf`），每个请求都要
`Authorization: Bearer <key>`；成功任务的 Markdown 放在 `markdown`，客户端按 Java 映射固定置信度 0.0。

`GET /healthz` 是 sidecar 自带的就绪探针，不属于 Atlas 协议。

## 离线自检

```bash
.venv/bin/python -m pytest deploy/ocr-sidecars/tests -q
```

自检用仓库里的**真实客户端**驱动 sidecar 的 `stub` 引擎：不需要权重、不需要网络，覆盖有序块与像素
多边形换算、语言映射、页级回退、失败任务与 `VLM_OOM`、畸形请求、MinerU 的 PDF 直通与图片转 PDF、
Bearer 鉴权，以及 sidecar 能在没有 `atlas_richie` 的系统解释器上启动。

## 真实模型

```bash
# PaddleOCR-VL（官方支持 CPU 与 Apple Silicon 的 PaddlePaddle 推理）
python -m pip install paddlepaddle==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cpu/
python -m pip install -U "paddleocr[doc-parser]>=3.8.0,<3.9.0"
python deploy/ocr-sidecars/paddle_vl_sidecar.py --engine paddleocr-vl --device cpu --port 50051

# MinerU（官方 4.x 默认安装即支持 macOS CPU 推理）
uv pip install -U "mineru>=4.0,<5"
export MINERU_MODEL_SOURCE=modelscope   # 本机 HuggingFace 不可达时走 ModelScope
python deploy/ocr-sidecars/mineru_sidecar.py --engine mineru --tier standard --port 50052 \
  --api-key "$ATLAS_MINERU_API_KEY"
```

引擎侧映射依据官方文档：PaddleOCR-VL 结果取 `parsing_res_list` 的 `block_bbox` / `block_label` /
`block_content`；MinerU 用 `mineru.parser.parse` 的 `result.markdown()`。

## 本机实测（2026-12-08，Apple M1 Max / macOS ARM64）

两个 sidecar 都已用真实模型跑通仓库自带的集成测试（`ATLAS_RICHIE_PADDLE_VL_URL`、
`ATLAS_RICHIE_MINERU_URL` + `ATLAS_RICHIE_MINERU_API_KEY`），生成的 `ATLAS 696` 图片均被识别。

模型环境装在仓库内的 `venv/`（已被 `.gitignore` 忽略），因为本机沙箱只允许工作区内的原子
rename，装到 `~/.venvs` 会在写 dist-info 时报 `Operation not permitted`。权重与缓存同样指向
工作区：

```bash
uv venv --no-cache venv/atlas-paddle-vl --python 3.12
uv pip install --no-cache --python venv/atlas-paddle-vl/bin/python \
  paddlepaddle==3.2.1 --index-url https://www.paddlepaddle.org.cn/packages/stable/cpu/
uv pip install --no-cache --python venv/atlas-paddle-vl/bin/python "paddleocr[doc-parser]>=3.8.0,<3.9.0"

uv venv --no-cache venv/atlas-mineru --python 3.12
uv pip install --no-cache --python venv/atlas-mineru/bin/python "mineru>=4.0,<5"
MINERU_HOME="$PWD/venv/models/mineru" MODELSCOPE_CACHE="$PWD/venv/models/modelscope" \
  MODELSCOPE_CREDENTIALS_PATH="$PWD/venv/models/modelscope-credentials" \
  venv/atlas-mineru/bin/mineru-kit models download --tier standard --source modelscope
```

启动 sidecar（本机 HuggingFace 不可达，两边都走 ModelScope）：

```bash
TMPDIR="$PWD/venv/tmp" PADDLE_PDX_CACHE_HOME="$PWD/venv/models/paddlex" \
  PADDLE_PDX_MODEL_SOURCE=modelscope PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
  MODELSCOPE_CACHE="$PWD/venv/models/modelscope" \
  MODELSCOPE_CREDENTIALS_PATH="$PWD/venv/models/modelscope-credentials" \
  venv/atlas-paddle-vl/bin/python deploy/ocr-sidecars/paddle_vl_sidecar.py \
  --engine paddleocr-vl --device cpu --port 50051

TMPDIR="$PWD/venv/tmp" MINERU_HOME="$PWD/venv/models/mineru" MINERU_MODEL_SOURCE=modelscope \
  MODELSCOPE_CACHE="$PWD/venv/models/modelscope" \
  MODELSCOPE_CREDENTIALS_PATH="$PWD/venv/models/modelscope-credentials" \
  venv/atlas-mineru/bin/python deploy/ocr-sidecars/mineru_sidecar.py \
  --engine mineru --tier basic --port 50052 --api-key "$ATLAS_MINERU_API_KEY"
```

已验证的坑：

- PaddleOCR-VL 的官方 BOS 权重源在本机被限速到约 90 KB/s 并会卡死，`PADDLE_PDX_MODEL_SOURCE=modelscope`
  可正常下载（约 10 MB/s）。
- MinerU 的 `standard` 档在本机加载 llama.cpp VLM 时崩溃（`GGML_ASSERT(buffer) failed`，SIGABRT），
  ONNX 小模型正常；因此本机部署用 `--tier basic`（仅 ONNX，不含 VLM），Markdown 质量低于 standard 档。
- MinerU sidecar 必须带 Bearer key：命令行 `--api-key` 或环境变量 `ATLAS_MINERU_API_KEY`，缺省直接拒绝启动。
