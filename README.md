
# Manual Upload to SQLITE3 DB
- prepair .sql file 
- run cmd
    - `uv run sqlite3 /volume1/docker/sigmatrader/data/bb_tasks.db < /volume1/docker/sigmatrader/data/insert_active_tasks.sql`

# Project Tree
project_root/
├── config.py              # 환경변수, 상수, 로거 공통 설정 (순환 참조 방지)
├── main.py                # 메인 WebSocket 트래킹 루프 및 주문/체결 감시 로직
├── data/
│   ├── __init__.py
│   ├── bb_tasks.db        # (실행 시 자동 생성)
│   └── sqlite_crud.py     # TaskStore 클래스 (SQLite CRUD 및 JSON 백업)
└── utils/
    ├── __init__.py
    ├── telegram.py        # 텔레그램 메시지 발송
    └── upbit_api.py       # 업비트 REST API 호출, 인증 헤더, 호가 단위 보정