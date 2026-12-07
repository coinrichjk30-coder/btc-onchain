# AWS Lambda: 매일 09:05(Asia/Seoul) EventBridge Scheduler가 부르면
# GitHub Actions의 collect.yml을 workflow_dispatch로 시작시킨다. (2026-12-07)
# - 수집은 GitHub에서 그대로 함. 여기선 "시작" 신호만 보냄.
# - 런타임: Python 3.12, 외부 패키지 없음(urllib만 사용).
# - 토큰: 환경변수 GITHUB_TOKEN (fine-grained, btc-onchain 저장소만, Actions: Read and write)
#   또는 SSM Parameter Store SecureString 이름을 환경변수 GITHUB_TOKEN_PARAM에 넣으면 그걸 읽음
#   (이때 Lambda 실행 역할에 ssm:GetParameter 권한 필요).
# - 성공 = HTTP 204. 실패하면 예외를 던져서 Lambda 오류로 남고 Scheduler 재시도가 돎.
import json
import os
import urllib.error
import urllib.request

OWNER_REPO = "coinrichjk30-coder/btc-onchain"
WORKFLOW = "collect.yml"
REF = "main"


def _token():
    param = os.environ.get("GITHUB_TOKEN_PARAM")
    if param:
        import boto3  # Lambda 기본 포함
        return boto3.client("ssm").get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if not tok:
        raise RuntimeError("GITHUB_TOKEN 환경변수(또는 GITHUB_TOKEN_PARAM)가 비어 있음")
    return tok


def lambda_handler(event, context):
    url = f"https://api.github.com/repos/{OWNER_REPO}/actions/workflows/{WORKFLOW}/dispatches"
    req = urllib.request.Request(
        url,
        data=json.dumps({"ref": REF}).encode(),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_token()}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "btc-onchain-aws-trigger",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            status = r.status
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"GitHub 응답 {e.code}: {body}")
    if status != 204:
        raise RuntimeError(f"예상 밖 응답 {status} (204여야 함)")
    print("workflow_dispatch 보냄: HTTP 204")
    return {"ok": True, "status": status}
