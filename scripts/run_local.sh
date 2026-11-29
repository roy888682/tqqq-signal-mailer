#!/usr/bin/env bash
# Linux·macOS 의 cron 에서 한 번 실행합니다. 설정은 프로젝트 폴더의 .env 에서 읽습니다.
#   chmod +x scripts/run_local.sh
#   crontab -e 에 추가(서버 시간대와 관계없이 한국 시간 화~토 08:00):
#     CRON_TZ=Asia/Seoul
#     0 8 * * 2-6 /절대/경로/tqqq-signal-mailer/scripts/run_local.sh
#   CRON_TZ 를 지원하지 않는 cron 이고 서버가 UTC 라면:  0 23 * * 1-5 ...
set -euo pipefail
cd "$(dirname "$0")/.."
exec "${PYTHON:-python3}" -m tqqq_signal --log-file logs/tqqq-signal.log "$@"
