"""One app: REST Commerce API, /mcp, and the Genie web page."""
import contextlib, json
from typing import Optional
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from . import agent, core
from .mcp_server import current_user, mcp

mcp_app = mcp.streamable_http_app()

@contextlib.asynccontextmanager
async def lifespan(_):
    async with mcp.session_manager.run():
        yield

app = FastAPI(title="Twiggy Genie", lifespan=lifespan)

@app.exception_handler(core.Rule)
async def rule_error(_, error): return JSONResponse({"error": str(error)}, status_code=400)

def auth(authorization: str = Header("")):
    uid = core.user_for(authorization.removeprefix("Bearer ").strip())
    if not uid: raise HTTPException(401, "missing or invalid bearer token")
    return uid

class Profile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "bengaluru"
    budget: Optional[float] = None
    address: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None

class Signup(Profile):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)

class Login(BaseModel):
    email: str
    password: str

class CartItem(BaseModel):
    dish_id: str
    quantity: int = 1

class Confirm(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False

class Chat(BaseModel):
    message: str = Field(min_length=1, max_length=1000)

@app.post("/api/eval/token")
def eval_token(p: Profile): return {"token": core.create_user(p.model_dump())}

@app.post("/api/signup")
def signup(s: Signup):
    return {"token": core.create_user(s.model_dump(), s.email.strip().lower(), s.password)}

@app.post("/api/login")
def do_login(body: Login): return {"token": core.login(body.email, body.password)}

@app.get("/api/profile")
def get_profile(uid=Depends(auth)): return core.profile(uid)

@app.put("/api/profile")
def put_profile(p: Profile, uid=Depends(auth)): return core.set_profile(uid, p.model_dump(exclude_unset=True))

@app.get("/api/restaurants")
def restaurants(query: str = "", cuisine: str = "", veg_only: bool = False, max_price: Optional[int] = None,
                min_rating: float = 0, max_eta: Optional[int] = None, uid=Depends(auth)):
    return core.search(uid, query, cuisine, veg_only, max_price, min_rating, max_eta)

@app.get("/api/restaurants/{rid}/menu")
def get_menu(rid: str, uid=Depends(auth)): return core.menu(uid, rid)

@app.get("/api/cart")
def cart(uid=Depends(auth)): return core.view_cart(uid)

@app.post("/api/cart")
def add(item: CartItem, uid=Depends(auth)): return core.add_to_cart(uid, item.dish_id, item.quantity)

@app.post("/api/orders/preview")
def preview(uid=Depends(auth)): return core.preview(uid)

@app.post("/api/orders")
def order(body: Confirm, uid=Depends(auth)):
    return core.place_order(uid, body.confirmation_id, body.confirm_high_value)

@app.get("/api/orders/{oid}")
def track(oid: str, uid=Depends(auth)): return core.track(uid, oid)

@app.post("/api/orders/{oid}/cancel")
def cancel(oid: str, uid=Depends(auth)): return core.cancel(uid, oid)

@app.post("/api/chat")
async def chat(body: Chat, uid=Depends(auth)):
    async def events():
        current_user.set(uid)
        async for event, data in agent.run(uid, body.message):
            yield f"data: {json.dumps({'type': event, **data, 'cart': core.view_cart(uid)})}\n\n"
    return StreamingResponse(events(), media_type="text/event-stream")

@app.get("/")
def home(): return FileResponse(core.ROOT / "static" / "index.html")

class McpAuth:
    """Sends /mcp to the MCP app after checking the bearer token."""
    def __init__(self, inner): self.inner = inner
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != "/mcp":
            return await self.inner(scope, receive, send)
        token = Request(scope).headers.get("authorization", "").removeprefix("Bearer ").strip()
        uid = core.user_for(token)
        if not uid: return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
        current_user.set(uid)
        await mcp_app({**scope, "path": "/mcp"}, receive, send)

app.add_middleware(McpAuth)
