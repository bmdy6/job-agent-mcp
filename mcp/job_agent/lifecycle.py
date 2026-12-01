"""Process control signals, distinct from application failures."""

class Terminated(BaseException):
    code = 'terminated'
