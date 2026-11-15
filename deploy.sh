#!/usr/bin/env bash
# 수동 배포: 빌드된 index.html + pbe.html을 gh-pages 브랜치에 푸시한다.
# (CI 제거 이후의 수동 갱신 절차: ./run.sh && ./deploy.sh)
set -e
cd "$(dirname "$0")"

[ -f index.html ] || { echo "index.html 없음. ./run.sh 먼저 실행"; exit 1; }
[ -f pbe.html ] || { echo "pbe.html 없음. ./run.sh 먼저 실행"; exit 1; }

B1=$(git hash-object -w index.html)
B2=$(git hash-object -w pbe.html)
TREE=$(printf "100644 blob $B1\tindex.html\n100644 blob $B2\tpbe.html\n" | git mktree)
C=$(git commit-tree $TREE -m "deploy: manual build $(date +%F)")
git push origin "$C:gh-pages" --force

echo ""
echo "=== 배포 완료: $C ==="
