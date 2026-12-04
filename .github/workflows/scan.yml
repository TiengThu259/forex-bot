name: Forex SMC Scanner

on:
  schedule:
    - cron: "*/5 * * * 1-5"
  workflow_dispatch:
    inputs:
      test:
        description: "Gửi tin nhắn thử Telegram"
        type: boolean
        default: false

permissions:
  contents: write

concurrency:
  group: forex-scan
  cancel-in-progress: false

jobs:
  scan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Cài thư viện
        run: pip install yfinance pandas numpy requests

      - name: Chạy bot
        env:
          TELEGRAM_TOKEN: ${{ secrets.TELEGRAM_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
        run: python scanner.py ${{ inputs.test && '--test' || '' }}

      - name: Lưu trạng thái
        run: |
          git config user.name "github-actions"
          git config user.email "actions@github.com"
          git add state.json || true
          git diff --cached --quiet || (git commit -m "update state" && git push)
