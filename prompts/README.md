# Folder Prompt

## Strategi (`prompts/<strategy>/`)

Setiap strategi punya satu folder, dengan nama folder = nama strategi dalam huruf kecil:

```
prompts/trend_pullback/
├── strategy.json   # metadata: name, display_name, description, trade_style, holding_period,
│                   #           suggested_htf/ltf, suggested_kline_limit, suggested_expiry_hours, min_rr
│                   #           (+ router_enabled bila false, seed_on_startup bila strategi bawaan)
└── prompt.txt      # isi system prompt (teks biasa, mudah dibaca dan di-diff)
```

- `seed_on_startup: true` hanya untuk strategi bawaan yang otomatis dibuat di tabel `strategies` saat startup bila belum ada.
- Sumber runtime tetap database (`strategies.prompt_text`). File ini dipakai untuk seed awal, `POST /api/strategies/sync-prompts`, dan fallback bila prompt di database kosong.
- Tambah strategi baru: buat folder baru dengan dua file di atas, lalu jalankan sync prompt dari dashboard.

## Agent AI Automation (`prompts/ai_automation/`)

- `entry_approval.txt`: system prompt Entry Approval Agent (`app/automation/entry_agent.py`).
- `position_manager.txt`: system prompt Position Manager Agent (`app/automation/position_manager.py`).

Prompt ini dibaca dari file setiap kali dibutuhkan, tanpa seed ke database.
