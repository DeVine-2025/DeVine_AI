class AppException(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


class GitCloneException(AppException):
    def __init__(self, message: str = "Git 클론 실패"):
        super().__init__(500, "GIT_CLONE_FAILED", message)


class GitAuthException(AppException):
    def __init__(self, message: str = "GitHub 인증 실패"):
        super().__init__(401, "GIT_AUTH_FAILED", message)


class RepoNotFoundException(AppException):
    def __init__(self, message: str = "레포지토리를 찾을 수 없습니다"):
        super().__init__(404, "REPO_NOT_FOUND", message)


class AnalysisException(AppException):
    def __init__(self, message: str = "코드 분석 실패"):
        super().__init__(500, "ANALYSIS_FAILED", message)


class NoContributionException(AppException):
    def __init__(self, message: str = "분석할 본인 커밋을 찾을 수 없습니다. 커밋에 쓴 이메일이 GitHub 계정에 등록되어 있는지 확인해 주세요"):
        super().__init__(422, "NO_CONTRIBUTION", message)


class CallbackException(AppException):
    def __init__(self, message: str = "콜백 전송 실패"):
        super().__init__(500, "CALLBACK_FAILED", message)


class OpenAIException(AppException):
    def __init__(self, message: str = "OpenAI API 호출 실패"):
        super().__init__(500, "OPENAI_API_FAILED", message)


class EmptyTextException(AppException):
    def __init__(self, message: str = "임베딩할 텍스트가 비어있습니다"):
        super().__init__(400, "EMPTY_TEXT", message)


class TextTooLongException(AppException):
    def __init__(self, message: str = "입력 텍스트가 너무 깁니다"):
        super().__init__(400, "TEXT_TOO_LONG", message)


class AuthorMatchException(AppException):
    def __init__(self, message: str = "유저 커밋 author 매칭 실패"):
        super().__init__(502, "AUTHOR_MATCH_FAILED", message)
