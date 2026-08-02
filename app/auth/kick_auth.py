from app.auth.base_oauth import BaseOAuthHandler


class KickOAuthHandler(BaseOAuthHandler):
    def __init__(self) -> None:
        super().__init__(
            platform_name="Kick",
            auth_url="https://id.kick.com/oauth/authorize",
            token_url="https://id.kick.com/oauth/token",
            scopes="user:read channel:read channel:write",
        )

    async def authenticate(self, client_id: str, client_secret: str) -> bool:
        # Kick требует использование PKCE протокола (S256)
        return await super().authenticate(client_id, client_secret, use_pkce=True)


_handler = KickOAuthHandler()

async def authenticate(client_id: str, client_secret: str) -> bool:
    return await _handler.authenticate(client_id, client_secret)

async def refresh(client_id: str, client_secret: str, refresh_token: str) -> bool:
    return await _handler.refresh(client_id, client_secret, refresh_token)
