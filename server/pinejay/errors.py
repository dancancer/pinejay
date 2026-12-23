class ApiError(Exception):
    """能直接告诉用户的错误。code 固定不变，界面按它翻译；message 是中文的兜底说明。"""

    def __init__(self, code: str, message: str, status: int = 400, details: dict | None = None, headers: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.details, self.headers = details or {}, headers or {}
