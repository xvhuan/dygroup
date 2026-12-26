class ChannelError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def channel_code(error, default):
    if isinstance(error, ChannelError):
        return error.code
    detail = str(error)
    if "需要二次身份验证" in detail or "触发人机验证" in detail:
        return "verification_required"
    if "unexepcted session length" in detail or "unexpected session length" in detail:
        return "im_session_invalid"
    if "身份安全 token 获取失败" in detail:
        return "identity_refresh_failed"
    return default
