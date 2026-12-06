# 서버 매일 수집(bidmate-daily)을 PC 에서 손으로 돌리기 (PC 의 PowerShell 에서 실행)
#
#   .\deploy\collect.ps1           # 지금 한 번 돌리고 로그 보기 (Ctrl+C 는 로그 보기만 끝냄, 수집은 서버에서 계속)
#   .\deploy\collect.ps1 -Status   # 돌고 있는지, 자동 수집 켜짐 여부, 마지막 실행 로그
#   .\deploy\collect.ps1 -Off      # 자동 수집(매일 12시 타이머) 끄기
#   .\deploy\collect.ps1 -On       # 자동 수집 켜기
#
# 돌리는 내용은 deploy/bidmate-daily.service 그대로: 공고 수집 → 제출서류 분석 → AI 초안 → 정리.
# SRM 요청 간격 60초라 공고 10건이면 1시간 반쯤 걸린다.
param([switch]$Status, [switch]$Off, [switch]$On)

$ErrorActionPreference = "Stop"
$Key = "$HOME\.ssh\bidmate_ed25519"
$Server = "root@211.233.216.208"

function Invoke-Remote([string]$Command) {
    ssh -i $Key $Server $Command
    if ($LASTEXITCODE -ne 0) { throw "서버 명령 실패 (exit $LASTEXITCODE): $Command" }
}

if ($Off) {
    Invoke-Remote "systemctl disable --now bidmate-daily.timer"
    Write-Host "자동 수집 꺼짐. 손으로 돌릴 때: .\deploy\collect.ps1"
    return
}
if ($On) {
    Invoke-Remote "systemctl enable --now bidmate-daily.timer && systemctl list-timers bidmate-daily.timer --no-pager"
    return
}
if ($Status) {
    ssh -i $Key $Server "echo -n '수집 지금: '; systemctl is-active bidmate-daily; echo -n '자동 수집: '; systemctl is-enabled bidmate-daily.timer; systemctl list-timers bidmate-daily.timer --all --no-pager; echo; journalctl -u bidmate-daily -n 30 --no-pager"
    return
}

$state = (ssh -i $Key $Server "systemctl is-active bidmate-daily").Trim()
if ($state -eq "activating" -or $state -eq "active") {
    Write-Host "이미 돌고 있어서 새로 시작하지 않고 로그만 봅니다."
} else {
    Invoke-Remote "systemctl start --no-block bidmate-daily"
    Write-Host "수집 시작. 로그를 봅니다 (Ctrl+C 는 로그 보기만 끝냄, 수집은 서버에서 계속)."
}
ssh -i $Key $Server "journalctl -u bidmate-daily -f -n 20 --no-pager"
