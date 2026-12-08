# atlas-richie-document-fetcher

把 URL 下载成 bytes/stream，并**真正执行** `document-parser` 的 `UrlFetchPolicy`。

此前 core 只有 SSRF 规则而没有执行者：`ParserRouter` 遇到 `UrlSource` 直接抛
「先下载再解析」。本包补上那个执行者。

依赖 `document-parser` + `httpx`。

## 安全设计

- **逐跳校验**：关闭 httpx 自动重定向，自己跟随；每一跳都重新解析 DNS 并对
  **所有**解析出的地址执行 `policy.permits`。否则一个公网 URL 可以 302 到
  `169.254.169.254` 绕过检查。
- **默认拒绝**：plain HTTP 与私网/环回/链路本地/保留地址默认拒绝（同 Java）；
  allowlist 是显式 opt-in，可覆盖私网拒绝但**不能**覆盖 HTTP 拒绝。
- **流式大小上限**：边下边计数，超过 `max_bytes` 立即中断，不先吞满内存。
- **超时**：connect / read 分别取自 policy。
- **连接目标**：每一跳只向本次通过策略的数字 IP 直连，连接失败时可尝试同次解析中的其他已批准地址。
  HTTP Host（含非默认端口）、TLS SNI 和证书主机名验证均使用原 URL 的主机身份。
  同一 IP 上的不同域名分别建立连接。此下载器直连目标，环境代理不参与转发。
  自定义 `client_factory` 应使用传入的 transport 和客户端选项。

## 用法

```python
from atlas_richie.document_fetcher import DocumentFetcher
from atlas_richie.document_parser import ParserRouter, Format
from atlas_richie.document_parser_pdf import PdfParser

fetcher = DocumentFetcher()
source = fetcher.fetch_source("https://example.com/report.pdf")
events = ParserRouter({Format.PDF: PdfParser()}).parse(source)
```
