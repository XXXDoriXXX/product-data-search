# Product Data Search

Сервіс знаходить характеристики, ціни, наявність і відгуки на побутову техніку в українському
інтернеті й віддає їх AI-агентам через MCP і HTTP API. Кожне значення має `confidence` і
`sources` (url, домен, час отримання, екстрактор). Дані сусідньої моделі не змішуються з
запитаною: `RB38T600FSA` і `RB38T603FSA` — різні товари.

Повний опис запуску, архітектури й метрик — нижче та в `docs/`.

## Підключення MCP

MCP-сервер `pds-mcp` — тонкий клієнт до HTTP API (за замовчуванням `http://localhost:8000`),
тому спершу має працювати API (`make up`).

### Claude Code

У репозиторії вже є `.mcp.json` (область `project`). Відкрийте `claude` у корені репозиторію й
підтвердьте сервер `product-data-search`. Або додайте вручну з будь-якого каталогу:

```bash
claude mcp add product-data-search -- uv run --directory /шлях/до/SEARCH pds-mcp --api-url http://localhost:8000
```

### Claude Desktop

`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) або
`%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "product-data-search": {
      "command": "uv",
      "args": ["run", "--directory", "/шлях/до/SEARCH", "pds-mcp", "--api-url", "http://localhost:8000"]
    }
  }
}
```

### Інструменти

| Інструмент | Що робить |
|---|---|
| `search_product` | усе про модель: характеристики, офери, відгуки |
| `get_specs` | характеристики з розв'язаними конфліктами (`specs`) і неперевірені (`disputed_specs`) |
| `find_offers` | магазин, ціна, наявність, url, `checked_at`; `used=true` — б/у (OLX) |
| `get_reviews` | текст, оцінка, дата, джерело (без імен авторів) |
| `submit_judgment` | вердикт агента same / different / unsure для `needs_judgment` типу identity |
| `submit_extraction` | поля, витягнуті агентом зі сторінки для `needs_judgment` типу extraction |

Перевірка без Claude: `uv run python scripts/mcp_smoke.py Samsung RB38T600FSA/UA` запускає
`pds-mcp` через stdio так само, як це робить Claude Code, і викликає `search_product`.
