"""Auth routes under /api/v1/auth: status, setup, login, logout and me."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from threadhaven_api.auth import service
from threadhaven_api.auth.deps import COOKIE_NAME, AuthContext, current_user, unauthorized
from threadhaven_api.db import get_db
from threadhaven_contracts.auth import AuthStatus, LoginRequest, Me, SetupRequest
from threadhaven_core.settings import Settings
from threadhaven_db.models import User

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

SECONDS_PER_DAY = 86400


def _set_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.session_days * SECONDS_PER_DAY,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@router.get("/status", response_model=AuthStatus, operation_id="getAuthStatus")
async def get_auth_status(db: AsyncSession = Depends(get_db)) -> AuthStatus:  # noqa: B008
    """Report whether the owner account still has to be created."""
    return AuthStatus(setup_required=not await service.has_owner(db))


@router.post("/setup", response_model=Me, status_code=201, operation_id="setup")
async def setup(
    body: SetupRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Me:
    """Create the owner, their workspace and a session; allowed once."""
    settings = _settings(request)
    try:
        issued = await service.setup_owner(
            db,
            display_name=body.display_name,
            password=body.password,
            now=request.app.state.clock(),
            session_days=settings.session_days,
            hash_limit=request.app.state.hash_limit,
        )
    except service.SetupAlreadyDoneError:
        raise HTTPException(status_code=409, detail="Setup is already done") from None
    _set_cookie(response, issued.token, settings)
    return issued.me


@router.post("/login", response_model=Me, operation_id="login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Me:
    """Log in with the owner password; ten failures in a row lock login for 15 minutes."""
    settings = _settings(request)
    try:
        issued = await service.verify_login(
            db,
            password=body.password,
            now=request.app.state.clock(),
            session_days=settings.session_days,
            hash_limit=request.app.state.hash_limit,
        )
    except service.InvalidCredentialsError:
        raise HTTPException(status_code=401, detail="Wrong password") from None
    except service.LockedError as error:
        raise HTTPException(
            status_code=423,
            detail="Too many failed logins",
            headers={"Retry-After": str(error.retry_after)},
        ) from None
    _set_cookie(response, issued.token, settings)
    return issued.me


@router.post("/logout", status_code=204, operation_id="logout")
async def logout(request: Request, db: AsyncSession = Depends(get_db)) -> Response:  # noqa: B008
    """Delete the session row and clear the cookie."""
    token = request.cookies.get(COOKIE_NAME)
    if token:
        await service.delete_session(db, token)
    response = Response(status_code=204)
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")
    return response


@router.get("/me", response_model=Me, operation_id="getMe")
async def get_me(
    context: AuthContext = Depends(current_user),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
) -> Me:
    """Return the signed-in owner."""
    user = await db.get(User, context.user_id)
    if user is None:
        raise unauthorized()
    display_name = user.display_name
    await db.rollback()
    return Me(user_id=context.user_id, workspace_id=context.workspace_id, display_name=display_name)
