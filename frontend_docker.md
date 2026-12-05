# SigmaTrader Frontend 개발 및 Docker 배포 가이드

호스트(NAS)에 Node.js를 직접 설치하지 않고, Docker 컨테이너만을 이용해 **① 임시 개발 서버로 실시간 UI 수정/확인**하고 **② 운영 `log-viewer` 컨테이너에 반영**하는 절차입니다.

## 1. 수정된 내용을 임시로 띄워 확인하는 방법 (Dev 서버)

기존에 실행 중인 운영 컨테이너(`bb-log-viewer`, `18085` 포트)를 중단하지 않고, 일회성 Vite 개발 서버(`15173` 포트)를 띄워 코드 저장 즉시 화면 변화를 확인합니다.

### 실행 명령어

프로젝트 루트(`/volume1/docker/sigmatrader`)에서 아래 명령을 실행합니다.

```
sudo docker run --rm -it \
  --name svelte-dev-temp \
  --add-host=host.docker.internal:host-gateway \
  -w /app \
  -v "$(pwd)/frontend:/app" \
  -p 15173:5173 \
  node:22-alpine \
  sh -c "npm install && npm run dev"

```

### 확인 및 사용 방법

1. 터미널에 Vite 서버 실행 로그(`http://0.0.0.0:5173`)가 출력되면 브라우저에서 접속합니다.

   * **접속 주소:** `http://<NAS_IP>:15173`

2. `frontend/src/App.svelte` 등 프론트엔드 파일을 수정하고 저장하면 별도 빌드 없이 브라우저 화면이 즉시 갱신(HMR)됩니다.

3. API 요청(`/api/*`, `/12345`)은 `vite.config.ts`의 프록시 설정을 통해 기존 운영 컨테이너(`18085`)로 자동 전달됩니다.

### 임시 서버 종료 방법

* 실행 중인 터미널에서 `Ctrl + C`를 누릅니다.

* `--rm` 옵션이 포함되어 있으므로 종료 즉시 `svelte-dev-temp` 컨테이너는 자동 삭제되며, 수정한 소스 코드는 `frontend/` 폴더에 그대로 유지됩니다.

## 2. 소스를 빌드해서 Docker로 다시 배포하는 방법 (운영 반영)

임시 서버에서 UI 수정과 동작 검증을 마친 뒤, 정적 파일(`frontend/dist`)로 빌드해 `bb-log-viewer` 컨테이너에 반영합니다.

### 사전 점검

1. 임시 개발 서버(`15173`)가 켜져 있다면 `Ctrl + C`로 종료합니다.

2. `Dockerfile.viewer`가 2단 빌드(1단계 `node:22-alpine`에서 `npm run build` → 2단계 `python:3.12-slim-bookworm`으로 `/app/frontend/dist` 복사)로 구성되어 있는지 확인합니다.

3. `log_viewer.py`에서 `/assets` 정적 마운트와 `"/"` 라우트가 `frontend/dist/index.html`을 반환하도록 연결되어 있는지 확인합니다.

### 빌드 및 컨테이너 재시작 명령어

프로젝트 루트(`/volume1/docker/sigmatrader`)에서 실행합니다. (`bb-sigma-trader` 트레이딩 엔진 컨테이너는 건드리지 않고 `log-viewer`만 교체합니다.)

```
sudo docker compose up -d --build --force-recreate log-viewer

```

### 정상 배포 검증

1. **컨테이너 상태 및 로그 확인:**

   ```
   sudo docker ps --filter "name=bb-log-viewer"
   sudo docker logs --tail 50 bb-log-viewer
   
   ```

   * 상태가 `Up`이고 `Uvicorn running on http://0.0.0.0:18085` 로그가 출력되어야 합니다.

2. **빌드 산출물 포함 여부 확인:**

   ```
   sudo docker exec bb-log-viewer ls -la /app/frontend/dist
   
   ```

   * `index.html`과 `assets/` 디렉터리가 존재해야 합니다.

3. **운영 주소 접속 확인:**

   * 브라우저에서 `http://<NAS_IP>:18085` (또는 연결된 도메인)로 접속하여 새로고침(`Ctrl + Shift + R` 강력 새로고침 권장) 후 수정된 화면이 정상 표시되는지 확인합니다.

## 3. 요약 비교

| 구분 | 임시 개발 서버 (`15173`) | 운영 Docker 재빌드 (`18085`) | 
| ----- | ----- | ----- | 
| **용도** | UI 레이아웃 수정 및 실시간 테스트 | 실제 서비스 반영 | 
| **반영 방식** | 파일 저장 즉시 자동 반영 (HMR) | 이미지 재빌드 후 반영 | 
| **종료 후 상태** | `Ctrl + C` 시 컨테이너 자동 삭제 | `unless-stopped`로 상시 실행 | 
| **핵심 명령어** | `docker run --rm -it ... npm run dev` | `docker compose up -d --build log-viewer` | 
