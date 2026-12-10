"""Validate and publish a reviewed BidMate Instagram photo."""

import argparse
import base64
from getpass import getpass
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


GRAPH_API = "https://graph.facebook.com/v27.0"
ACCOUNT = "srm_bidmate"
ACCOUNT_ID = "17841461629184910"
PHOTO_DIRECTORY = Path("docs/promotion/instagram/assets")
MEDIA_BRANCH = "instagram-media"


def validate_post(post):
    if not isinstance(post, dict) or set(post) not in (
        {"image_url", "caption"}, {"image_path", "caption"},
    ):
        raise ValueError("Enter a caption and exactly one of image_url or image_path.")
    caption = post["caption"]
    if not isinstance(caption, str) or not caption.strip() or len(caption) > 2200:
        raise ValueError("Enter a non-empty caption of at most 2200 characters.")
    if "image_url" not in post:
        return post
    url = post["image_url"]
    if not isinstance(url, str) or any(char.isspace() for char in url):
        raise ValueError("Enter a public HTTPS JPEG URL.")
    image = urlsplit(url)
    if image.scheme != "https" or not image.hostname or image.username is not None:
        raise ValueError("Enter a public HTTPS JPEG URL without embedded credentials.")
    return post


def photo_as_jpeg(image_path):
    if not isinstance(image_path, str) or not image_path:
        raise ValueError(f"Enter a PNG or JPEG path in {PHOTO_DIRECTORY.as_posix()}/.")
    path = Path(image_path)
    if (path.parent != PHOTO_DIRECTORY or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}
            or path.resolve().parent != Path.cwd() / PHOTO_DIRECTORY
            or path.is_symlink() or not path.is_file()):
        raise ValueError(f"Place the PNG or JPEG directly in {PHOTO_DIRECTORY.as_posix()}/.")

    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("Pillow is required to convert an image file.") from None

    try:
        with Image.open(path, formats=("PNG", "JPEG")) as source:
            if getattr(source, "is_animated", False):
                raise ValueError("Select a single, still image.")
            photo = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        raise ValueError("The file could not be read as a PNG or JPEG.") from None

    width, height = photo.size
    if not 0.75 <= width / height <= 1.91:
        raise ValueError("Use a photo with an aspect ratio between 3:4 and 1.91:1.")
    photo.thumbnail((1440, 1800), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", photo.size, "white")
    canvas.paste(photo, mask=photo.getchannel("A"))
    output = BytesIO()
    canvas.save(output, "JPEG", quality=92, optimize=True)
    return output.getvalue()


def github_request(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(
        "https://api.github.com" + path, data=data, method=method,
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def host_photo(jpeg):
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    sha = os.environ.get("GITHUB_SHA", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (not re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not re.fullmatch(r"[0-9]+", run_id) or not os.environ.get("GH_TOKEN")):
        raise ValueError("Image file publishing requires the GitHub Actions publishing job.")

    api = f"/repos/{repo}"
    ref = f"{api}/git/ref/heads/{MEDIA_BRANCH}"
    try:
        github_request(ref)
    except HTTPError as error:
        if error.code != 404:
            raise
        try:
            github_request(f"{api}/git/refs", {"ref": f"refs/heads/{MEDIA_BRANCH}", "sha": sha})
        except HTTPError as create_error:
            if create_error.code != 422:
                raise
            github_request(ref)

    path = f"instagram-media/{run_id}.jpg"
    payload = {
        "message": f"Host Instagram photo for run {run_id}",
        "branch": MEDIA_BRANCH,
        "content": base64.b64encode(jpeg).decode("ascii"),
    }
    for attempt in range(4):
        try:
            commit = github_request(f"{api}/contents/{path}", payload, method="PUT")["commit"]["sha"]
            break
        except HTTPError as error:
            if error.code != 409 or attempt == 3:
                raise
            time.sleep(attempt + 1)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("GitHub did not return the image commit SHA.")

    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{path}"
    for attempt in range(4):
        try:
            with urlopen(url, timeout=15) as response:
                if response.read(len(jpeg) + 1) == jpeg:
                    return url
        except HTTPError as error:
            if error.code != 404:
                raise
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise ValueError("The hosted JPEG is not accessible without GitHub authentication.")


def normalize_token(token):
    token = token.strip().lstrip("\ufeff").strip()
    if len(token) >= 2 and token[0] in {"'", '"'} and token[-1] == token[0]:
        token = token[1:-1].strip()
    token = re.sub(r"^Bearer[ \t]+", "", token, count=1, flags=re.IGNORECASE)
    if not token:
        raise ValueError("INSTAGRAM_ACCESS_TOKEN is missing.")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ValueError(
            "Invalid access token format. Copy the token value from Meta and paste it on one line. "
            "Leave out any URL, variable assignment, or JSON."
        )
    return token


def meta_request(token, path, stage, body=None):
    token = normalize_token(token)
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(
        GRAPH_API + path, data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)
        if not isinstance(payload, dict):
            raise ValueError("Unexpected response.")
        return payload
    except HTTPError as error:
        details = {}
        raw = b""
        try:
            raw = error.read(8192)
            payload = json.loads(raw)
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                details = payload["error"]
        except (OSError, ValueError):
            pass
        codes = [f"{label} {details[field]}" for field, label in (
            ("code", "Meta code"), ("error_subcode", "subcode"),
        ) if type(details.get(field)) is int]
        if not codes:
            content_type = error.headers.get_content_type() if error.headers else ""
            kind = {"application/json": "JSON", "text/html": "HTML"}.get(content_type, "other")
            graph_headers = bool(error.headers and (
                error.headers.get("x-fb-trace-id") or error.headers.get("x-fb-request-id")))
            codes = [f"body {kind}, {len(raw)} bytes", f"Meta trace header {'present' if graph_headers else 'absent'}"]
        status = ", ".join([f"HTTP {error.code}", *codes])
        raise ValueError(f"{stage} failed ({status}).") from None
    except (URLError, OSError, ValueError):
        raise ValueError(f"{stage} failed or returned an unreadable response.") from None


def account_id(token):
    profile = meta_request(token, f"/{ACCOUNT_ID}?fields=id,username", "Account lookup")
    if profile.get("username") != ACCOUNT or str(profile.get("id")) != ACCOUNT_ID:
        raise ValueError(f"Meta did not return the expected @{ACCOUNT} account.")
    return ACCOUNT_ID


def prepare_photo(token, account, post):
    container = meta_request(token, f"/{account}/media", "Photo preparation", post)
    container_id = str(container.get("id", ""))
    if not container_id.isascii() or not container_id.isdigit():
        raise ValueError("Meta did not return a photo container ID.")
    return container_id


def publish_photo(token, account, post):
    container_id = prepare_photo(token, account, post)
    try:
        result = meta_request(token, f"/{account}/media_publish", "Photo publishing",
                              {"creation_id": container_id})
        media_id = str(result.get("id", ""))
        if not media_id.isascii() or not media_id.isdigit():
            raise ValueError("Meta did not confirm publication.")
    except ValueError as error:
        raise ValueError(f"{error} Check the Instagram feed before retrying.") from None
    return media_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "check", "publish", "dry-run"))
    parser.add_argument("post_file", nargs="?", type=Path)
    parser.add_argument("--prompt-token", action="store_true", help="Read the token without echoing it.")
    parser.add_argument("--show-token-input", action="store_true", help="Read the token with visible input.")
    args = parser.parse_args()
    try:
        if args.mode != "check":
            if args.post_file:
                raw_post = json.loads(args.post_file.read_text(encoding="utf-8"))
            else:
                raw_post = {"caption": os.environ.get("POST_CAPTION")}
                for field in ("image_url", "image_path"):
                    if value := os.environ.get(f"POST_{field.upper()}"):
                        raw_post[field] = value
            post = validate_post(raw_post)
            if "image_path" in post:
                jpeg = photo_as_jpeg(post["image_path"])
        if args.mode == "validate":
            print("Instagram photo and caption validated.")
            return 0
        if args.show_token_input:
            token = input("Instagram token: ")
        elif args.prompt_token:
            token = getpass("Instagram token: ")
        else:
            token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "")
        account = account_id(token)
        if args.mode in ("publish", "dry-run"):
            if "image_path" in post:
                try:
                    post = {"image_url": host_photo(jpeg), "caption": post["caption"]}
                except HTTPError as error:
                    raise ValueError(f"GitHub photo hosting failed (HTTP {error.code}).") from None
                except (OSError, KeyError, TypeError):
                    raise ValueError("GitHub photo hosting failed or returned an unreadable response.") from None
            if args.mode == "dry-run":
                container_id = prepare_photo(token, account, post)
                print(f"Dry run OK: Meta accepted the photo (container ID {container_id}). Nothing was published.")
                return 0
            media_id = publish_photo(token, account, post)
            print(f"Published to @{ACCOUNT}. Instagram media ID: {media_id}")
        else:
            print(f"Connection verified for @{ACCOUNT}.")
        return 0
    except EOFError:
        print("::error::Could not read the Instagram token.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
