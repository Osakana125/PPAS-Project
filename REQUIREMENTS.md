# Project Requirements: Persistent Point Automation Server (PPAS)

## 1. プロジェクト概要
本プロジェクトは、ヘッドレスブラウザを利用して各種ポイントサイトのデイリータスクを自動化し、24時間稼働するポイ活自動化サーバー（PPAS）を構築する。
対象環境はMini PC（Ubuntu等Linux環境推奨）上のDockerコンテナとする。

## 2. システムアーキテクチャ
- **コンテナ構成**: `Docker` + `Docker Compose`
- **ベースイメージ**: `mcr.microsoft.com/playwright/python:v1.40.0-jammy` (または最新のPlaywright公式Pythonイメージ)
- **主要コンポーネント**:
  1. **Crawler Engine**: Playwrightによるヘッドレスブラウザ制御。
  2. **Scheduler**: `APScheduler`を用いたタスクの定時実行とJitter（実行揺らぎ）管理。
  3. **2FA API Server**: FastAPIを用いた2段階認証突破用のWebhook受付サーバー。
  4. **Storage Volume**: セッション情報（Cookies, LocalStorage）とSQLite DBの永続化マウント。

## 3. 技術スタック
- **Language**: Python 3.10+
- **Browser Automation**: Playwright, `playwright-stealth` (Bot検知回避必須)
- **Async Framework**: `asyncio`
- **API Server**: `FastAPI`, `Uvicorn`
- **Task Scheduling**: `APScheduler`
- **Database**: SQLite3 (`SQLAlchemy` または標準 `sqlite3`)
- **Notification**: Discord Webhook (エラー通知、2FA画像送信、実行・成果報告)

## 4. ディレクトリ構造
実装時は以下のディレクトリ構造を構築すること。

```text
/
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── .env.example
├── .gitignore
├── REQUIREMENTS.md (This file)
├── data/
│   ├── sessions/      # Playwrightのstorage_state用JSON
│   └── ppas.db        # SQLiteデータベース
└── src/
    ├── main.py        # エントリーポイント、スケジューラ起動
    ├── api_server.py  # 2FA受付用FastAPIサーバー
    ├── core/
    │   ├── browser_manager.py # Playwright+Stealthのラッパークラス
    │   ├── config.py          # .env読み込み設定
    │   └── logger.py          # ロギング設定
    ├── services/
    │   ├── notifier.py        # Discord Webhook送信処理 (通常/Embed対応)
    │   └── db_manager.py      # SQLiteを用いた履歴保存・集計処理
    └── tasks/
        ├── base_task.py       # タスクの抽象基底クラス (実行報告・DB保存機能内包)
        ├── daily_report.py    # 1日1回の成果集計・報告タスク
        └── rakuten.py         # 楽天ラッキーくじ等の実装例