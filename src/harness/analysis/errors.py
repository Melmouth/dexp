"""Public analytical failure without source exception or credentials."""


class AnalysisError(ValueError):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code, self.details = code, details
