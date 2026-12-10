# BidMate 인스타그램 사진 게시

게시할 PNG 또는 JPEG 파일과 캡션을 준비한다. 이미 공개 HTTPS JPEG 주소가 있으면 파일 대신 주소를 사용할 수 있다.

## PR로 검토한 뒤 자동 게시

1. GitHub Actions 워크플로를 `main`에 반영한다. 저장소의 Actions Secret `INSTAGRAM_ACCESS_TOKEN`에는 `srm_bidmate`를 공유한 Meta 통합 로그인 토큰을 등록한다.
2. 같은 저장소에서 작업 브랜치를 만든다. 사진을 `docs/promotion/instagram/assets/입찰메이트_메인화면.png`에 추가하고, 아래 예시를 `docs/promotion/instagram/posts/beta-announcement.json`처럼 영문·숫자·하이픈·밑줄로 이름을 지어 같은 PR에 추가한다.

```json
{
  "image_path": "docs/promotion/instagram/assets/입찰메이트_메인화면.png",
  "caption": "입찰메이트 업데이트 소식을 소개합니다."
}
```

3. `main` 대상 PR에서 팀원이 이미지와 캡션을 검토하고 **Validate post for review** 결과를 확인한다. 기존 JPEG 링크를 사용한다면 `image_path` 대신 `image_url`에 로그인 없이 열리는 HTTPS 주소를 쓴다.
4. PR을 병합하면 **Publish Instagram photo**가 PNG 또는 JPEG를 게시용 JPEG로 변환한다. 변환한 사진을 이 공개 저장소의 `instagram-media` 브랜치에 저장하고, 해당 커밋의 고정 주소로 Meta API를 호출해 `@srm_bidmate`에 게시한다. 실행 로그의 Instagram media ID와 인스타그램 피드에서 결과를 확인한다.

일반 코드 PR, 머지 없이 닫은 PR, 기존 요청 파일의 수정, Actions 재실행은 자동 게시 대상에서 제외한다. 게시 요청 파일은 이력으로 보관하고 새 게시물에는 새 파일 이름을 사용한다.

## 수동 확인과 게시

- **Actions → Check Instagram connection → Run workflow**에서 토큰과 팀 계정 연결을 확인한다.
- **Publish Instagram photo → Run workflow**에서 `main`에 올라간 사진의 `image_path` 또는 공개 JPEG 주소 `image_url` 중 하나와 캡션을 입력하고 `publish`를 선택한다. 해제하면 계정 연결만 확인한다.
- 게시하지 않고 Meta가 사진을 받아들이는지만 보려면 `publish`는 해제하고 `dry_run`을 선택한다. 사진을 이 저장소의 `instagram-media` 브랜치에 올리고 Meta에 게시물 컨테이너만 만든 뒤 `Dry run OK` 로그를 남긴다. 인스타그램에는 올라가지 않는다.
- 사진 비율은 3:4~1.91:1이면 통과한다. 3:4(세로형)는 Meta가 받아들이는지 확인 중이므로 `dry_run`으로 먼저 확인한다.
- 게시 요청이 시간 초과하거나 결과가 불명확한 경우, 피드에 이미 보이는지 확인한 뒤 다시 게시할지 결정한다.
