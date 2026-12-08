# Архитектура MAP

Актуальная архитектура этой ветки — [Storage V2](STORAGE_ARCHITECTURE_V2.md). [Карта модулей](../PROJECT_MAP.md), [индекс файлов](../FILE_INDEX.md), [жизненный цикл](DATA_LIFECYCLE.md), [машинный контракт](storage-layout-v2.json).

Прежние схемы PhotoSorter/data, Models, named volumes и прежние инструкции сохранены только в истории Git. Не применять их на новом VPS. Статус готовности — [финальный отчёт](STORAGE_V2_FINAL_REPORT.md).

[Инструменты: перекодирование](TOOLS_CONVERSION.md) — новый тип общей FIFO и временное поддерево в едином Storage V2, без второго сервиса обработки.
