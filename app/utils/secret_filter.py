"""외부 모델에 보내기 전에 비밀 파일을 빼고 비밀값을 가린다."""

import os
import re

SECRET_MASK = "[비밀값 숨김]"

_SECRET_EXTENSIONS = {
    ".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".ppk", ".tfstate", ".tfvars",
}
_SECRET_NAMES = {".npmrc", ".netrc", ".pypirc", ".dev.vars", "id_rsa", "id_ed25519", "id_ecdsa"}
_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")
_SECRET_DATA_FILE = re.compile(r"(secret|credential|service[-_]?account|adminsdk).*\.(json|ya?ml|properties|toml|ini|conf|txt|xml)$")

# 압축된 코드처럼 아주 긴 줄에서도 느려지지 않게 반복 길이를 제한한다
_KEY_NAME = r"(?:password|passwd|secret|token|credential|(?:api|access|private)[_-]?key)[\w.-]{0,60}"
_KNOWN_FORMATS = re.compile(
    r"-----BEGIN[^-]*PRIVATE KEY-----[A-Za-z0-9+/=\s\\]*"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\b(?:gh[pousr]_|github_pat_)\w{20,}"
    r"|\bsk-[\w-]{20,}"
    r"|\b[spr]k_(?:live|test)_\w{10,}"
    r"|\bAIza[\w-]{30,}"
    r"|\bxox[a-z]-[\w-]{10,}"
    r"|\beyJ[\w-]{10,2000}\.eyJ[\w-]+(?:\.[\w-]+)?"
    r"|^[-+]?[ \t]*[A-Za-z0-9+/]{60,}={0,2}[ \t]*$",
    re.MULTILINE,
)
_URL_PASSWORD = re.compile(r"(://[^\s:/@]+:)[^\s@/${}]+(?=@)")
_QUOTED_VALUE = re.compile(rf"({_KEY_NAME}[\"']?[ \t]*[:=][ \t]*([\"'`]))[^\s\"'`${{}}<>]{{8,}}(?=\2|$)", re.IGNORECASE | re.MULTILINE)
# 따옴표가 없으면 변수나 타입 이름과 구분하려고 숫자가 섞인 값만 가린다
_BARE_VALUE = re.compile(
    rf"({_KEY_NAME}[ \t]*[:=][ \t]*)(?=\S{{0,200}}\d)[^\s\"'`${{}}<>()\[\];,=][^\s\"'`${{}}<>()\[\];,]{{7,}}(?=\s|$)", re.IGNORECASE)


def is_secret_file(path: str) -> bool:
    name = os.path.basename(path).lower()
    if name.endswith(_ENV_TEMPLATE_SUFFIXES):
        return False
    return (
        name in _SECRET_NAMES
        or name.startswith(".env")
        or os.path.splitext(name)[1] in _SECRET_EXTENSIONS
        or bool(_SECRET_DATA_FILE.search(name))
    )


def mask_secrets(text: str) -> str:
    text = _KNOWN_FORMATS.sub(SECRET_MASK, text)
    text = _URL_PASSWORD.sub(rf"\g<1>{SECRET_MASK}", text)
    text = _QUOTED_VALUE.sub(rf"\g<1>{SECRET_MASK}", text)
    return _BARE_VALUE.sub(rf"\g<1>{SECRET_MASK}", text)
