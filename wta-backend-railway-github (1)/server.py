from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, UploadFile, File, Form
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Dict, Any
import uuid
from datetime import datetime, timezone, timedelta
import bcrypt
import jwt
from bson import ObjectId
import shutil
import aiofiles
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
import asyncio
import json
import random

# Emergent LLM Integration for Trivia Questions
from emergentintegrations.llm.chat import LlmChat, UserMessage

ROOT_DIR = Path(__file__).parent
UPLOAD_DIR = ROOT_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
(UPLOAD_DIR / "videos").mkdir(exist_ok=True)
(UPLOAD_DIR / "thumbnails").mkdir(exist_ok=True)

load_dotenv(ROOT_DIR / '.env')

# MongoDB connection with retry and connection pooling for stability
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(
    mongo_url,
    maxPoolSize=50,
    minPoolSize=10,
    maxIdleTimeMS=300000,  # 5 minutes idle timeout
    connectTimeoutMS=20000,  # 20 second connect timeout
    serverSelectionTimeoutMS=20000,  # 20 second server selection
    socketTimeoutMS=60000,  # 60 second socket timeout
    retryWrites=True,
    retryReads=True,
    heartbeatFrequencyMS=10000,  # Heartbeat every 10 seconds to keep connection alive
)
db = client[os.environ['DB_NAME']]

# Helper function to ensure DB connection is alive
async def ensure_db_connection():
    """Ping MongoDB to ensure connection is alive, reconnect if needed"""
    try:
        await client.admin.command('ping')
        return True
    except Exception as e:
        logger.warning(f"MongoDB ping failed, attempting reconnect: {e}")
        try:
            # Force reconnection by accessing the database
            await db.list_collection_names()
            return True
        except Exception as e2:
            logger.error(f"MongoDB reconnection failed: {e2}")
            return False

# JWT Config
JWT_SECRET = os.environ.get('JWT_SECRET_KEY', 'default-secret')
JWT_ALGORITHM = os.environ.get('JWT_ALGORITHM', 'HS256')
JWT_EXPIRATION = int(os.environ.get('JWT_EXPIRATION_HOURS', 24))

# Stripe Config
STRIPE_API_KEY = os.environ.get('STRIPE_API_KEY')

# Emergent LLM Key for Trivia Questions
EMERGENT_LLM_KEY = os.environ.get('EMERGENT_LLM_KEY')

app = FastAPI(title="World Talent Arena API")
api_router = APIRouter(prefix="/api")
security = HTTPBearer()

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ============== MODELS ==============

class UserCreate(BaseModel):
    email: EmailStr
    password: str
    username: str
    display_name: Optional[str] = None
    referral_code: Optional[str] = None  # Code used to sign up

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserResponse(BaseModel):
    id: str
    email: str
    username: str
    display_name: str
    avatar_url: Optional[str] = None
    wallet_balance: float = 0.0
    total_votes_received: int = 0
    total_wins: int = 0
    total_gifts_given: int = 0
    total_gifts_received: int = 0
    followers_count: int = 0
    following_count: int = 0
    gifter_badge: Optional[dict] = None
    is_contestant: bool = False
    is_admin: bool = False
    phone_number: Optional[str] = None
    phone_verified: bool = False
    referral_code: Optional[str] = None  # User's own referral code
    referral_count: int = 0  # Number of successful referrals
    referral_earnings: float = 0.0  # Total earnings from referrals
    created_at: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse
    is_admin: bool = False

class PhoneVerifyRequest(BaseModel):
    phone_number: str

class OTPVerifyRequest(BaseModel):
    phone_number: str
    otp: str

class CategoryResponse(BaseModel):
    id: str
    name: str
    slug: str
    description: str
    image_url: str
    active_competitions: int = 0

class CompetitionCreate(BaseModel):
    title: str
    description: str
    category_id: str
    video_url: str
    thumbnail_url: Optional[str] = None

class CompetitionResponse(BaseModel):
    id: str
    title: str
    description: str
    category_id: str
    category_name: str
    video_url: str
    thumbnail_url: Optional[str] = None
    contestant_id: str
    contestant_name: str
    contestant_avatar: Optional[str] = None
    vote_count: int = 0
    gift_count: int = 0
    status: str = "pending"
    created_at: str

class BattleResponse(BaseModel):
    id: str
    tournament_id: str
    round_number: int
    contestant_a: dict
    contestant_b: dict
    winner_id: Optional[str] = None
    status: str = "active"
    votes_a: int = 0
    votes_b: int = 0
    end_time: str

class VoteCreate(BaseModel):
    battle_id: str
    contestant_id: str

class GiftResponse(BaseModel):
    id: str
    name: str
    icon: str
    price: int
    animation_type: str

class SendGiftRequest(BaseModel):
    gift_id: str
    recipient_id: str
    competition_id: Optional[str] = None
    battle_id: Optional[str] = None
    tournament_id: Optional[str] = None

class TournamentContestant(BaseModel):
    user_id: str
    display_name: str
    avatar_url: Optional[str] = None
    votes: int = 0
    gifts: int = 0
    status: str = "active"  # active, eliminated, winner

class TournamentRound(BaseModel):
    round_number: int
    name: str  # "Round 1", "Round 2", "Quarter Finals", "Semi Finals", "Finals"
    contestants: List[dict]
    start_time: str
    end_time: str
    status: str = "pending"  # pending, active, completed
    advancing_count: int  # How many advance to next round

class TournamentResponse(BaseModel):
    id: str
    name: str
    category_id: str
    category_name: str
    tier: Optional[str] = "Standard"  # Standard, Advance, Elite
    status: str  # registration, round_1, round_2, round_3, finals, completed
    registration_fee: float
    prize_pool: float
    max_participants: int
    current_participants: int
    start_date: str
    rounds: List[dict]
    current_round: Optional[int] = None
    round_end_time: Optional[str] = None
    contestants: Optional[List[dict]] = None
    winners: Optional[List[dict]] = None

# ============== USER POSTS MODELS ==============

class UserPostCreate(BaseModel):
    caption: Optional[str] = None
    media_type: str = "image"  # "image" or "video"

class UserPostResponse(BaseModel):
    id: str
    user_id: str
    user_display_name: str
    user_avatar: Optional[str] = None
    media_url: str
    media_type: str  # "image" or "video"
    thumbnail_url: Optional[str] = None
    caption: Optional[str] = None
    likes_count: int = 0
    comments_count: int = 0
    created_at: str

class PostCommentCreate(BaseModel):
    text: str

class PostCommentResponse(BaseModel):
    id: str
    post_id: str
    user_id: str
    user_display_name: str
    user_avatar: Optional[str] = None
    text: str
    created_at: str

# ============== MESSAGING MODELS ==============

class ConversationCreate(BaseModel):
    participant_ids: List[str]  # For DM: 1 user, For group: multiple users
    name: Optional[str] = None  # Required for group chats
    is_group: bool = False

class ConversationResponse(BaseModel):
    id: str
    participants: List[dict]  # [{id, display_name, avatar_url}]
    name: Optional[str] = None  # For group chats
    is_group: bool = False
    last_message: Optional[dict] = None
    unread_count: int = 0
    created_at: str
    updated_at: str

class MessageCreate(BaseModel):
    text: str

class MessageResponse(BaseModel):
    id: str
    conversation_id: str
    sender_id: str
    sender_display_name: str
    sender_avatar: Optional[str] = None
    text: str
    read_by: List[str] = []
    created_at: str

# ============== HIGHLIGHTS MODELS ==============

class HighlightType:
    TOURNAMENT_WINNER = "tournament_winner"
    CLOSE_MATCH = "close_match"
    UPSET_VICTORY = "upset_victory"
    BIGGEST_VOTE_MARGIN = "biggest_vote_margin"
    MOST_GIFTED = "most_gifted"
    COMEBACK_STORY = "comeback_story"
    FINAL_SHOWDOWN = "final_showdown"
    THIRD_PLACE_BATTLE = "third_place_battle"
    ROUND_RECAP = "round_recap"

class TournamentHighlight(BaseModel):
    id: str
    tournament_id: str
    tournament_name: str
    highlight_type: str
    title: str
    description: str
    featured_contestants: List[dict]  # [{user_id, display_name, avatar_url, video_url}]
    stats: Optional[dict] = None  # Votes, gifts, margins, etc.
    video_url: Optional[str] = None  # Featured video clip
    thumbnail_url: Optional[str] = None
    created_at: str
    views: int = 0
    likes: int = 0

class ContestantRegister(BaseModel):
    tournament_id: str

class WalletTopupRequest(BaseModel):
    package_id: str
    origin_url: str

# ============== TRIVIA GAME MODELS ==============

class TriviaQuestion(BaseModel):
    id: str
    question: str
    options: List[str]  # 4 options (A, B, C, D)
    correct_answer: int  # Index 0-3
    difficulty: str  # "easy", "medium", "hard"
    topic: str  # history, geography, biology, science, current_events
    time_limit: int = 5  # seconds

class TriviaGameSession(BaseModel):
    id: str
    user_id: str
    tournament_id: str
    matchup_id: Optional[str] = None
    questions: List[dict]  # List of question data
    current_question: int = 0
    answers: List[dict] = []  # [{question_id, answer, correct, time_taken}]
    score: float = 0.0
    started_at: str
    completed_at: Optional[str] = None
    status: str = "in_progress"  # in_progress, completed

class TriviaAnswerSubmit(BaseModel):
    question_id: str
    answer: int  # 0-3 index
    time_taken: float  # seconds taken to answer

# Trivia difficulty settings by tier
TRIVIA_DIFFICULTY_BY_TIER = {
    "standard": {"easy": 12, "medium": 6, "hard": 2},   # More easy questions
    "advance": {"easy": 6, "medium": 10, "hard": 4},    # Balanced
    "elite": {"easy": 2, "medium": 8, "hard": 10}       # More hard questions
}

TRIVIA_TOPICS = ["history", "geography", "biology", "science", "current_events"]

# Platform fee configuration
PLATFORM_FEE_PERCENT = 0.20  # 20% goes to platform
MAX_ENTRIES_PER_CATEGORY = 32

# Tournament bracket configuration
ROUND_DURATION_HOURS = 24
BRACKET_ROUNDS = [
    {"round": 1, "name": "Round 1", "matchups": 16},      # 32 → 16
    {"round": 2, "name": "Round 2", "matchups": 8},       # 16 → 8
    {"round": 3, "name": "Quarter Finals", "matchups": 4}, # 8 → 4
    {"round": 4, "name": "Semi Finals", "matchups": 2},    # 4 → 2 finalists + 2 for 3rd place match
    {"round": 5, "name": "Finals", "matchups": 2},         # Finals (1st/2nd) + 3rd Place Match
]

# Gifter Badge Tiers (Diamond/Gem themed)
GIFTER_BADGES = [
    {"tier": "stone", "name": "Stone", "min_gifts": 0, "icon": "◇", "color": "#9CA3AF", "description": "Just getting started"},
    {"tier": "bronze", "name": "Bronze Gem", "min_gifts": 10, "icon": "◆", "color": "#CD7F32", "description": "Generous supporter"},
    {"tier": "silver", "name": "Silver Gem", "min_gifts": 50, "icon": "◆", "color": "#C0C0C0", "description": "Valued patron"},
    {"tier": "gold", "name": "Gold Gem", "min_gifts": 100, "icon": "💎", "color": "#FFD700", "description": "Elite supporter"},
    {"tier": "platinum", "name": "Platinum Gem", "min_gifts": 250, "icon": "💎", "color": "#E5E4E2", "description": "Legendary patron"},
    {"tier": "diamond", "name": "Diamond", "min_gifts": 500, "icon": "💎", "color": "#B9F2FF", "description": "Diamond class gifter"},
    {"tier": "royal_diamond", "name": "Royal Diamond", "min_gifts": 1000, "icon": "👑💎", "color": "#9333EA", "description": "Ultimate benefactor"},
]

def get_gifter_badge(total_gifts: int) -> dict:
    """Calculate gifter badge based on total gifts given"""
    badge = GIFTER_BADGES[0]  # Default to Stone
    for b in GIFTER_BADGES:
        if total_gifts >= b["min_gifts"]:
            badge = b
    
    # Calculate progress to next tier
    current_idx = GIFTER_BADGES.index(badge)
    next_badge = GIFTER_BADGES[current_idx + 1] if current_idx < len(GIFTER_BADGES) - 1 else None
    
    progress = 100
    gifts_to_next = 0
    if next_badge:
        gifts_in_tier = total_gifts - badge["min_gifts"]
        tier_range = next_badge["min_gifts"] - badge["min_gifts"]
        progress = min(100, int((gifts_in_tier / tier_range) * 100))
        gifts_to_next = next_badge["min_gifts"] - total_gifts
    
    return {
        "tier": badge["tier"],
        "name": badge["name"],
        "icon": badge["icon"],
        "color": badge["color"],
        "description": badge["description"],
        "total_gifts": total_gifts,
        "progress_to_next": progress,
        "gifts_to_next_tier": gifts_to_next,
        "next_tier": next_badge["name"] if next_badge else None
    }

class WithdrawalRequest(BaseModel):
    amount: float
    method: str  # "paypal" or "bank"
    paypal_email: Optional[str] = None
    bank_account_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_routing_number: Optional[str] = None
    bank_name: Optional[str] = None

class WithdrawalResponse(BaseModel):
    id: str
    user_id: str
    amount: float
    method: str
    status: str
    created_at: str
    processed_at: Optional[str] = None

class PaymentMethodUpdate(BaseModel):
    paypal_email: Optional[str] = None
    bank_account_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_routing_number: Optional[str] = None
    bank_name: Optional[str] = None

# ============== AUTH HELPERS ==============

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())

def create_token(user_id: str, is_admin: bool = False) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRATION)
    payload = {"sub": user_id, "exp": expire, "is_admin": is_admin}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        # Ensure DB connection before query
        await ensure_db_connection()
        
        user = await db.users.find_one({"id": user_id}, {"_id": 0})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

async def get_admin_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Require admin privileges"""
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        # Ensure DB connection before query
        await ensure_db_connection()
        
        user = await db.users.find_one({"id": user_id}, {"_id": 0})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        if not user.get("is_admin", False):
            raise HTTPException(status_code=403, detail="Admin access required")
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

async def get_optional_user(request: Request):
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return None
    try:
        token = auth_header.split(" ")[1]
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        if user_id:
            await ensure_db_connection()
            return await db.users.find_one({"id": user_id}, {"_id": 0})
    except Exception:
        pass
    return None

# ============== HEALTH CHECK ==============

@api_router.get("/health")
async def health_check():
    """Health check endpoint for deployment verification"""
    try:
        # Check MongoDB connection with reconnection attempt
        await ensure_db_connection()
        await db.command("ping")
        db_status = "connected"
    except Exception as e:
        logger.error(f"Health check DB error: {e}")
        db_status = "disconnected"
    
    return {
        "status": "healthy",
        "database": db_status,
        "version": "1.0.0",
        "app": "World Talent Arena",
        "timestamp": datetime.now(timezone.utc).isoformat()
    }

@api_router.get("/ping")
async def ping():
    """Simple ping endpoint for keep-alive services"""
    return {"pong": True, "timestamp": datetime.now(timezone.utc).isoformat()}

# ============== AUTH ENDPOINTS ==============

# Referral configuration
REFERRAL_BONUS = 5.0  # Bonus coins for referrer when referee joins a tournament

def generate_referral_code(username: str) -> str:
    """Generate a unique referral code based on username"""
    import hashlib
    unique_part = hashlib.md5(f"{username}{uuid.uuid4()}".encode()).hexdigest()[:6].upper()
    return f"{username[:4].upper()}{unique_part}"

@api_router.post("/auth/register", response_model=TokenResponse)
async def register(data: UserCreate):
    existing = await db.users.find_one({"$or": [{"email": data.email}, {"username": data.username}]})
    if existing:
        raise HTTPException(status_code=400, detail="Email or username already exists")
    
    # Handle referral code
    referred_by = None
    if data.referral_code:
        referrer = await db.users.find_one({"referral_code": data.referral_code.upper()}, {"_id": 0})
        if referrer:
            referred_by = referrer["id"]
    
    user_id = str(uuid.uuid4())
    referral_code = generate_referral_code(data.username)
    
    user = {
        "id": user_id,
        "email": data.email,
        "username": data.username,
        "display_name": data.display_name or data.username,
        "password_hash": hash_password(data.password),
        "avatar_url": None,
        "wallet_balance": 0.0,
        "total_votes_received": 0,
        "total_wins": 0,
        "is_contestant": False,
        "is_admin": False,
        "registered_tournaments": [],
        "referral_code": referral_code,
        "referred_by": referred_by,
        "referral_count": 0,
        "referral_earnings": 0.0,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.users.insert_one(user)
    
    # Record referral if applicable
    if referred_by:
        await db.referrals.insert_one({
            "id": str(uuid.uuid4()),
            "referrer_id": referred_by,
            "referee_id": user_id,
            "status": "registered",  # registered -> tournament_joined -> paid
            "bonus_paid": False,
            "created_at": datetime.now(timezone.utc).isoformat()
        })
    
    token = create_token(user_id)
    user_response = UserResponse(
        id=user["id"], email=user["email"], username=user["username"],
        display_name=user["display_name"], avatar_url=user["avatar_url"],
        wallet_balance=user["wallet_balance"], total_votes_received=user["total_votes_received"],
        total_wins=user["total_wins"], is_contestant=user["is_contestant"],
        phone_number=user.get("phone_number"), phone_verified=user.get("phone_verified", False),
        referral_code=user["referral_code"], referral_count=user["referral_count"],
        referral_earnings=user["referral_earnings"],
        created_at=user["created_at"]
    )
    return TokenResponse(access_token=token, user=user_response)

@api_router.post("/auth/login", response_model=TokenResponse)
async def login(data: UserLogin):
    # Ensure DB connection is alive before login attempt
    await ensure_db_connection()
    
    user = await db.users.find_one({"email": data.email}, {"_id": 0})
    if not user or not verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    token = create_token(user["id"], user.get("is_admin", False))
    user_response = UserResponse(
        id=user["id"], email=user["email"], username=user["username"],
        display_name=user["display_name"], avatar_url=user.get("avatar_url"),
        wallet_balance=user.get("wallet_balance", 0), total_votes_received=user.get("total_votes_received", 0),
        total_wins=user.get("total_wins", 0), is_contestant=user.get("is_contestant", False),
        is_admin=user.get("is_admin", False),
        phone_number=user.get("phone_number"), phone_verified=user.get("phone_verified", False),
        referral_code=user.get("referral_code"), referral_count=user.get("referral_count", 0),
        referral_earnings=user.get("referral_earnings", 0.0),
        created_at=user["created_at"]
    )
    return TokenResponse(access_token=token, user=user_response, is_admin=user.get("is_admin", False))

@api_router.get("/auth/me", response_model=UserResponse)
async def get_me(user: dict = Depends(get_current_user)):
    # Ensure DB connection is alive
    await ensure_db_connection()
    
    gifter_badge = get_gifter_badge(user.get("total_gifts_given", 0))
    
    # Get follow counts
    followers_count = await db.follows.count_documents({"following_id": user["id"]})
    following_count = await db.follows.count_documents({"follower_id": user["id"]})
    
    return UserResponse(
        id=user["id"], email=user["email"], username=user["username"],
        display_name=user["display_name"], avatar_url=user.get("avatar_url"),
        wallet_balance=user.get("wallet_balance", 0), total_votes_received=user.get("total_votes_received", 0),
        total_wins=user.get("total_wins", 0), 
        total_gifts_given=user.get("total_gifts_given", 0),
        total_gifts_received=user.get("total_gifts_received", 0),
        followers_count=followers_count,
        following_count=following_count,
        gifter_badge=gifter_badge,
        is_contestant=user.get("is_contestant", False),
        phone_number=user.get("phone_number"), phone_verified=user.get("phone_verified", False),
        referral_code=user.get("referral_code"), referral_count=user.get("referral_count", 0),
        referral_earnings=user.get("referral_earnings", 0.0),
        created_at=user["created_at"], is_admin=user.get("is_admin", False)
    )

# ============== PHONE VERIFICATION (MOCK OTP) ==============

@api_router.post("/auth/send-otp")
async def send_otp(data: PhoneVerifyRequest, user: dict = Depends(get_current_user)):
    """Send OTP to phone number (MOCK - displays OTP in response for testing)"""
    phone = data.phone_number.strip()
    
    # Basic phone validation
    if len(phone) < 10:
        raise HTTPException(status_code=400, detail="Invalid phone number")
    
    # Generate 6-digit OTP
    otp = str(random.randint(100000, 999999))
    
    # Store OTP with expiration (5 minutes)
    await db.otp_codes.delete_many({"user_id": user["id"]})  # Clear old OTPs
    await db.otp_codes.insert_one({
        "user_id": user["id"],
        "phone_number": phone,
        "otp": otp,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    })
    
    # Update user's phone number
    await db.users.update_one({"id": user["id"]}, {"$set": {"phone_number": phone}})
    
    # MOCK: Return OTP in response (in production, send via Twilio SMS)
    logger.info(f"OTP for {phone}: {otp}")
    return {
        "message": "OTP sent successfully",
        "phone_number": phone,
        "mock_otp": otp,  # REMOVE IN PRODUCTION - only for testing
        "note": "This is a test OTP. In production, this will be sent via SMS."
    }

@api_router.post("/auth/verify-otp")
async def verify_otp(data: OTPVerifyRequest, user: dict = Depends(get_current_user)):
    """Verify OTP and mark phone as verified"""
    otp_record = await db.otp_codes.find_one({
        "user_id": user["id"],
        "phone_number": data.phone_number,
        "otp": data.otp
    }, {"_id": 0})
    
    if not otp_record:
        raise HTTPException(status_code=400, detail="Invalid OTP")
    
    # Check expiration
    expires_at = datetime.fromisoformat(otp_record["expires_at"].replace('Z', '+00:00'))
    if datetime.now(timezone.utc) > expires_at:
        raise HTTPException(status_code=400, detail="OTP has expired. Please request a new one.")
    
    # Mark phone as verified
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {"phone_number": data.phone_number, "phone_verified": True}}
    )
    
    # Delete used OTP
    await db.otp_codes.delete_many({"user_id": user["id"]})
    
    return {"message": "Phone number verified successfully", "phone_verified": True}

# ============== CATEGORIES ==============

@api_router.get("/categories", response_model=List[CategoryResponse])
async def get_categories():
    categories = await db.categories.find({}, {"_id": 0}).to_list(100)
    if not categories:
        # Seed default categories
        default_categories = [
            {"id": str(uuid.uuid4()), "name": "Singing", "slug": "singing", "description": "Show off your vocal talent", "image_url": "https://images.unsplash.com/photo-1760254168998-c9236ff8f3a9?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
            {"id": str(uuid.uuid4()), "name": "Dancing", "slug": "dancing", "description": "Move to the beat and impress", "image_url": "https://images.unsplash.com/photo-1548123378-bde4eca81d2d?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
            {"id": str(uuid.uuid4()), "name": "Rap Battles", "slug": "rap", "description": "Spit bars and drop beats", "image_url": "https://images.unsplash.com/photo-1558609018-d72e3bf79f1b?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
            {"id": str(uuid.uuid4()), "name": "Trivia", "slug": "trivia", "description": "Test your knowledge", "image_url": "https://images.unsplash.com/photo-1700700739024-a7631cca697c?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
            {"id": str(uuid.uuid4()), "name": "Inventions", "slug": "inventions", "description": "Showcase your innovations", "image_url": "https://images.unsplash.com/photo-1655890954744-c9650a3b570d?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
            {"id": str(uuid.uuid4()), "name": "Comedy", "slug": "comedy", "description": "Make the world laugh with your funny videos", "image_url": "https://images.unsplash.com/photo-1527224857830-43a7acc85260?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0},
        ]
        await db.categories.insert_many(default_categories)
        categories = default_categories
    else:
        # Check if Comedy category exists, add it if not (for existing deployments)
        comedy_exists = any(c.get("slug") == "comedy" for c in categories)
        if not comedy_exists:
            comedy_category = {"id": str(uuid.uuid4()), "name": "Comedy", "slug": "comedy", "description": "Make the world laugh with your funny videos", "image_url": "https://images.unsplash.com/photo-1527224857830-43a7acc85260?crop=entropy&cs=srgb&fm=jpg&q=85", "active_competitions": 0}
            await db.categories.insert_one(comedy_category)
            categories.append(comedy_category)
    return categories

@api_router.get("/categories/{slug}", response_model=CategoryResponse)
async def get_category(slug: str):
    category = await db.categories.find_one({"slug": slug}, {"_id": 0})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    return category

@api_router.get("/categories/{slug}/can-upload")
async def check_can_upload_to_category(slug: str, user: dict = Depends(get_current_user)):
    """Check if user can upload videos to this category (must have registered for a tournament)"""
    category = await db.categories.find_one({"slug": slug}, {"_id": 0})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    # Check if user has registered for a tournament in this category
    user_tournaments = await db.tournaments.find({
        "category_id": category["id"],
        "registered_users": user["id"]
    }).to_list(100)
    
    can_upload = len(user_tournaments) > 0
    
    # Get available tournaments if user can't upload
    available_tournaments = []
    if not can_upload:
        available_tournaments = await db.tournaments.find({
            "category_id": category["id"],
            "status": "registration"
        }, {"_id": 0, "id": 1, "name": 1, "registration_fee": 1, "tier": 1}).to_list(10)
    
    return {
        "can_upload": can_upload,
        "category_name": category["name"],
        "category_id": category["id"],
        "registered_tournaments": len(user_tournaments),
        "available_tournaments": available_tournaments,
        "message": None if can_upload else f"Register for a {category['name']} tournament to upload videos"
    }

# ============== COMPETITIONS ==============

@api_router.post("/competitions", response_model=CompetitionResponse)
async def create_competition(data: CompetitionCreate, user: dict = Depends(get_current_user)):
    category = await db.categories.find_one({"id": data.category_id}, {"_id": 0})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    # Check if user has registered (paid) for a tournament in this category
    user_tournaments = await db.tournaments.find({
        "category_id": data.category_id,
        "registered_users": user["id"]
    }).to_list(100)
    
    if not user_tournaments:
        raise HTTPException(
            status_code=403, 
            detail=f"You must register and pay for a tournament in the {category['name']} category before uploading videos. Visit the Tournaments page to register."
        )
    
    # Check if category has reached max entries
    current_entries = await db.competitions.count_documents({"category_id": data.category_id, "status": "active"})
    if current_entries >= MAX_ENTRIES_PER_CATEGORY:
        raise HTTPException(status_code=400, detail=f"This category has reached the maximum of {MAX_ENTRIES_PER_CATEGORY} entries")
    
    # Check if user already has an entry in this category
    existing_entry = await db.competitions.find_one({
        "category_id": data.category_id,
        "contestant_id": user["id"],
        "status": "active"
    })
    if existing_entry:
        raise HTTPException(status_code=400, detail="You already have an active entry in this category")
    
    comp_id = str(uuid.uuid4())
    competition = {
        "id": comp_id,
        "title": data.title,
        "description": data.description,
        "category_id": data.category_id,
        "category_name": category["name"],
        "video_url": data.video_url,
        "thumbnail_url": data.thumbnail_url,
        "contestant_id": user["id"],
        "contestant_name": user["display_name"],
        "contestant_avatar": user.get("avatar_url"),
        "vote_count": 0,
        "gift_count": 0,
        "status": "active",
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.competitions.insert_one(competition)
    await db.categories.update_one({"id": data.category_id}, {"$set": {"active_competitions": current_entries + 1}})
    
    # Remove MongoDB's _id field before returning
    competition.pop('_id', None)
    return competition

@api_router.get("/competitions", response_model=List[CompetitionResponse])
async def get_competitions(category_id: Optional[str] = None, limit: int = 20):
    query = {"status": "active"}
    if category_id:
        query["category_id"] = category_id
    competitions = await db.competitions.find(query, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    return competitions

@api_router.get("/competitions/{comp_id}", response_model=CompetitionResponse)
async def get_competition(comp_id: str):
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    return comp

# ============== COMMENTS & REACTIONS ==============

# Available reaction types
REACTION_TYPES = ["fire", "heart", "clap", "wow", "laugh", "sad"]

class CommentCreate(BaseModel):
    content: str
    parent_id: Optional[str] = None  # For replies

class ReactionCreate(BaseModel):
    reaction_type: str

@api_router.get("/competitions/{comp_id}/comments")
async def get_competition_comments(comp_id: str, limit: int = 50, skip: int = 0):
    """Get comments for a competition video"""
    # Verify competition exists
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    
    # Get top-level comments (no parent_id)
    comments = await db.comments.find(
        {"competition_id": comp_id, "parent_id": None},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Get user details and replies for each comment
    enriched_comments = []
    for comment in comments:
        user = await db.users.find_one(
            {"id": comment["user_id"]},
            {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1}
        )
        
        # Get replies count
        replies_count = await db.comments.count_documents({"parent_id": comment["id"]})
        
        # Get reactions for this comment
        reactions = await db.comment_reactions.aggregate([
            {"$match": {"comment_id": comment["id"]}},
            {"$group": {"_id": "$reaction_type", "count": {"$sum": 1}}}
        ]).to_list(10)
        reaction_counts = {r["_id"]: r["count"] for r in reactions}
        
        enriched_comments.append({
            **comment,
            "user": user,
            "replies_count": replies_count,
            "reactions": reaction_counts
        })
    
    total = await db.comments.count_documents({"competition_id": comp_id, "parent_id": None})
    
    return {"comments": enriched_comments, "total": total}

@api_router.get("/comments/{comment_id}/replies")
async def get_comment_replies(comment_id: str, limit: int = 20, skip: int = 0):
    """Get replies to a comment"""
    replies = await db.comments.find(
        {"parent_id": comment_id},
        {"_id": 0}
    ).sort("created_at", 1).skip(skip).limit(limit).to_list(limit)
    
    # Enrich with user data
    enriched_replies = []
    for reply in replies:
        user = await db.users.find_one(
            {"id": reply["user_id"]},
            {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1}
        )
        
        reactions = await db.comment_reactions.aggregate([
            {"$match": {"comment_id": reply["id"]}},
            {"$group": {"_id": "$reaction_type", "count": {"$sum": 1}}}
        ]).to_list(10)
        reaction_counts = {r["_id"]: r["count"] for r in reactions}
        
        enriched_replies.append({
            **reply,
            "user": user,
            "reactions": reaction_counts
        })
    
    total = await db.comments.count_documents({"parent_id": comment_id})
    
    return {"replies": enriched_replies, "total": total}

@api_router.post("/competitions/{comp_id}/comments")
async def create_comment(comp_id: str, data: CommentCreate, user: dict = Depends(get_current_user)):
    """Add a comment to a competition video"""
    # Verify competition exists
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    
    if not data.content or len(data.content.strip()) == 0:
        raise HTTPException(status_code=400, detail="Comment content is required")
    
    if len(data.content) > 1000:
        raise HTTPException(status_code=400, detail="Comment too long (max 1000 characters)")
    
    # If it's a reply, verify parent comment exists
    if data.parent_id:
        parent = await db.comments.find_one({"id": data.parent_id}, {"_id": 0})
        if not parent:
            raise HTTPException(status_code=404, detail="Parent comment not found")
    
    comment_id = str(uuid.uuid4())
    comment = {
        "id": comment_id,
        "competition_id": comp_id,
        "user_id": user["id"],
        "content": data.content.strip(),
        "parent_id": data.parent_id,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.comments.insert_one(comment)
    
    # Remove MongoDB _id field
    comment.pop('_id', None)
    
    # Update competition comment count
    await db.competitions.update_one(
        {"id": comp_id},
        {"$inc": {"comment_count": 1}}
    )
    
    # Return enriched comment
    user_data = {
        "id": user["id"],
        "display_name": user["display_name"],
        "username": user["username"],
        "avatar_url": user.get("avatar_url")
    }
    
    return {
        **comment,
        "user": user_data,
        "replies_count": 0,
        "reactions": {}
    }

@api_router.delete("/comments/{comment_id}")
async def delete_comment(comment_id: str, user: dict = Depends(get_current_user)):
    """Delete a comment (only by owner or admin)"""
    comment = await db.comments.find_one({"id": comment_id}, {"_id": 0})
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    
    if comment["user_id"] != user["id"] and not user.get("is_admin", False):
        raise HTTPException(status_code=403, detail="Not authorized to delete this comment")
    
    # Delete comment and all its replies
    await db.comments.delete_many({"$or": [{"id": comment_id}, {"parent_id": comment_id}]})
    
    # Delete associated reactions
    await db.comment_reactions.delete_many({"comment_id": comment_id})
    
    # Update competition comment count
    await db.competitions.update_one(
        {"id": comment["competition_id"]},
        {"$inc": {"comment_count": -1}}
    )
    
    return {"message": "Comment deleted successfully"}

@api_router.post("/comments/{comment_id}/reactions")
async def add_reaction(comment_id: str, data: ReactionCreate, user: dict = Depends(get_current_user)):
    """Add a reaction to a comment"""
    if data.reaction_type not in REACTION_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid reaction type. Valid types: {', '.join(REACTION_TYPES)}")
    
    comment = await db.comments.find_one({"id": comment_id}, {"_id": 0})
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    
    # Check if user already reacted with this type
    existing = await db.comment_reactions.find_one({
        "comment_id": comment_id,
        "user_id": user["id"],
        "reaction_type": data.reaction_type
    }, {"_id": 0})
    
    if existing:
        # Remove reaction (toggle off)
        await db.comment_reactions.delete_one({"id": existing["id"]})
        return {"message": "Reaction removed", "action": "removed"}
    
    # Add new reaction
    reaction_id = str(uuid.uuid4())
    await db.comment_reactions.insert_one({
        "id": reaction_id,
        "comment_id": comment_id,
        "user_id": user["id"],
        "reaction_type": data.reaction_type,
        "created_at": datetime.now(timezone.utc).isoformat()
    })
    
    return {"message": "Reaction added", "action": "added"}

@api_router.get("/competitions/{comp_id}/reactions")
async def get_competition_reactions(comp_id: str, user: dict = Depends(get_optional_user)):
    """Get aggregated reactions for a competition video"""
    # Verify competition exists
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    
    # Get aggregated reactions
    reactions = await db.video_reactions.aggregate([
        {"$match": {"competition_id": comp_id}},
        {"$group": {"_id": "$reaction_type", "count": {"$sum": 1}}}
    ]).to_list(10)
    
    reaction_counts = {r["_id"]: r["count"] for r in reactions}
    
    # Check user's reaction if logged in
    user_reaction = None
    if user:
        user_react = await db.video_reactions.find_one({
            "competition_id": comp_id,
            "user_id": user["id"]
        }, {"_id": 0})
        if user_react:
            user_reaction = user_react["reaction_type"]
    
    return {
        "reactions": reaction_counts,
        "total": sum(reaction_counts.values()),
        "user_reaction": user_reaction
    }

@api_router.post("/competitions/{comp_id}/reactions")
async def add_video_reaction(comp_id: str, data: ReactionCreate, user: dict = Depends(get_current_user)):
    """Add a reaction to a competition video"""
    if data.reaction_type not in REACTION_TYPES:
        raise HTTPException(status_code=400, detail=f"Invalid reaction type. Valid types: {', '.join(REACTION_TYPES)}")
    
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if not comp:
        raise HTTPException(status_code=404, detail="Competition not found")
    
    # Check if user already reacted
    existing = await db.video_reactions.find_one({
        "competition_id": comp_id,
        "user_id": user["id"]
    })
    
    if existing:
        if existing["reaction_type"] == data.reaction_type:
            # Remove reaction (toggle off)
            await db.video_reactions.delete_one({"id": existing["id"]})
            return {"message": "Reaction removed", "action": "removed"}
        else:
            # Change reaction type
            await db.video_reactions.update_one(
                {"id": existing["id"]},
                {"$set": {"reaction_type": data.reaction_type}}
            )
            return {"message": "Reaction updated", "action": "updated", "new_type": data.reaction_type}
    
    # Add new reaction
    reaction_id = str(uuid.uuid4())
    await db.video_reactions.insert_one({
        "id": reaction_id,
        "competition_id": comp_id,
        "user_id": user["id"],
        "reaction_type": data.reaction_type,
        "created_at": datetime.now(timezone.utc).isoformat()
    })
    
    return {"message": "Reaction added", "action": "added"}

# ============== VIDEO UPLOAD ==============

MAX_VIDEO_SIZE = 100 * 1024 * 1024  # 100MB max
ALLOWED_VIDEO_TYPES = ["video/mp4", "video/webm", "video/quicktime", "video/x-msvideo", "video/x-m4v"]
MAX_VIDEO_DURATION = 180  # 3 minutes in seconds

@api_router.post("/upload/video")
async def upload_video(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user)
):
    # Validate file type
    if file.content_type not in ALLOWED_VIDEO_TYPES:
        raise HTTPException(
            status_code=400, 
            detail="Invalid file type. Allowed types: MP4, WebM, MOV, AVI, M4V"
        )
    
    # Read file and check size
    contents = await file.read()
    if len(contents) > MAX_VIDEO_SIZE:
        raise HTTPException(
            status_code=400, 
            detail=f"File too large. Maximum size is {MAX_VIDEO_SIZE // (1024*1024)}MB"
        )
    
    # Generate unique filename
    file_ext = file.filename.split('.')[-1] if '.' in file.filename else 'mp4'
    video_id = str(uuid.uuid4())
    filename = f"{video_id}.{file_ext}"
    filepath = UPLOAD_DIR / "videos" / filename
    
    # Save file
    async with aiofiles.open(filepath, 'wb') as f:
        await f.write(contents)
    
    # Generate video URL
    video_url = f"/api/uploads/videos/{filename}"
    
    # Record upload
    upload_record = {
        "id": video_id,
        "user_id": user["id"],
        "filename": filename,
        "original_filename": file.filename,
        "content_type": file.content_type,
        "size": len(contents),
        "url": video_url,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.uploads.insert_one(upload_record)
    
    return {
        "id": video_id,
        "url": video_url,
        "filename": filename,
        "size": len(contents)
    }

@api_router.post("/upload/thumbnail")
async def upload_thumbnail(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user)
):
    # Validate file type
    allowed_types = ["image/jpeg", "image/png", "image/webp", "image/gif"]
    if file.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Invalid file type. Allowed: JPEG, PNG, WebP, GIF")
    
    # Read file and check size (5MB max for thumbnails)
    contents = await file.read()
    if len(contents) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Thumbnail too large. Maximum size is 5MB")
    
    # Generate unique filename
    file_ext = file.filename.split('.')[-1] if '.' in file.filename else 'jpg'
    thumb_id = str(uuid.uuid4())
    filename = f"{thumb_id}.{file_ext}"
    filepath = UPLOAD_DIR / "thumbnails" / filename
    
    # Save file
    async with aiofiles.open(filepath, 'wb') as f:
        await f.write(contents)
    
    thumbnail_url = f"/api/uploads/thumbnails/{filename}"
    
    return {
        "id": thumb_id,
        "url": thumbnail_url,
        "filename": filename
    }

@api_router.post("/competitions/with-video")
async def create_competition_with_video(
    title: str = Form(...),
    description: str = Form(""),
    category_id: str = Form(...),
    video: UploadFile = File(...),
    thumbnail: Optional[UploadFile] = File(None),
    user: dict = Depends(get_current_user)
):
    """Create a competition entry with direct video upload"""
    
    category = await db.categories.find_one({"id": category_id}, {"_id": 0})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    # Check if user has registered (paid) for a tournament in this category
    user_tournaments = await db.tournaments.find({
        "category_id": category_id,
        "registered_users": user["id"]
    }).to_list(100)
    
    if not user_tournaments:
        raise HTTPException(
            status_code=403, 
            detail=f"You must register and pay for a tournament in the {category['name']} category before uploading videos. Visit the Tournaments page to register."
        )
    
    # Check entry limits
    current_entries = await db.competitions.count_documents({"category_id": category_id, "status": "active"})
    if current_entries >= MAX_ENTRIES_PER_CATEGORY:
        raise HTTPException(status_code=400, detail=f"This category has reached the maximum of {MAX_ENTRIES_PER_CATEGORY} entries")
    
    existing_entry = await db.competitions.find_one({
        "category_id": category_id,
        "contestant_id": user["id"],
        "status": "active"
    })
    if existing_entry:
        raise HTTPException(status_code=400, detail="You already have an active entry in this category")
    
    # Validate and save video
    if video.content_type not in ALLOWED_VIDEO_TYPES:
        raise HTTPException(status_code=400, detail="Invalid video format. Allowed: MP4, WebM, MOV, AVI, M4V")
    
    video_contents = await video.read()
    if len(video_contents) > MAX_VIDEO_SIZE:
        raise HTTPException(status_code=400, detail=f"Video too large. Maximum size is {MAX_VIDEO_SIZE // (1024*1024)}MB")
    
    video_ext = video.filename.split('.')[-1] if '.' in video.filename else 'mp4'
    video_id = str(uuid.uuid4())
    video_filename = f"{video_id}.{video_ext}"
    video_filepath = UPLOAD_DIR / "videos" / video_filename
    
    async with aiofiles.open(video_filepath, 'wb') as f:
        await f.write(video_contents)
    
    video_url = f"/api/uploads/videos/{video_filename}"
    
    # Handle thumbnail
    thumbnail_url = None
    if thumbnail:
        thumb_contents = await thumbnail.read()
        thumb_ext = thumbnail.filename.split('.')[-1] if '.' in thumbnail.filename else 'jpg'
        thumb_filename = f"{video_id}_thumb.{thumb_ext}"
        thumb_filepath = UPLOAD_DIR / "thumbnails" / thumb_filename
        
        async with aiofiles.open(thumb_filepath, 'wb') as f:
            await f.write(thumb_contents)
        
        thumbnail_url = f"/api/uploads/thumbnails/{thumb_filename}"
    
    # Create competition
    comp_id = str(uuid.uuid4())
    competition = {
        "id": comp_id,
        "title": title,
        "description": description,
        "category_id": category_id,
        "category_name": category["name"],
        "video_url": video_url,
        "thumbnail_url": thumbnail_url,
        "contestant_id": user["id"],
        "contestant_name": user["display_name"],
        "contestant_avatar": user.get("avatar_url"),
        "vote_count": 0,
        "gift_count": 0,
        "status": "active",
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.competitions.insert_one(competition)
    await db.categories.update_one({"id": category_id}, {"$set": {"active_competitions": current_entries + 1}})
    
    # Remove MongoDB's _id field before returning
    competition.pop('_id', None)
    return competition

# ============== TOURNAMENTS ==============

@api_router.get("/tournaments", response_model=List[TournamentResponse])
async def get_tournaments(category_id: Optional[str] = None):
    query = {}
    if category_id:
        query["category_id"] = category_id
    tournaments = await db.tournaments.find(query, {"_id": 0}).to_list(100)
    
    if not tournaments:
        # Seed sample tournaments with different entry tiers
        categories = await db.categories.find({}, {"_id": 0}).to_list(100)
        sample_tournaments = []
        
        # Tournament tiers: Standard ($10), Advance ($50), Elite ($100)
        tiers = [
            {"name": "Standard", "fee": 10.0, "suffix": "Open Championship"},
            {"name": "Advance", "fee": 50.0, "suffix": "Pro League"},
            {"name": "Elite", "fee": 100.0, "suffix": "Grand Masters"},
        ]
        
        for cat in categories[:3]:  # First 3 categories
            for tier in tiers:
                t_id = str(uuid.uuid4())
                sample_tournaments.append({
                    "id": t_id,
                    "name": f"{cat['name']} {tier['suffix']}",
                    "category_id": cat["id"],
                    "category_name": cat["name"],
                    "tier": tier["name"],  # Standard, Advance, or Elite
                    "status": "registration",
                    "registration_fee": tier["fee"],
                    "prize_pool": 0.0,  # Starts at 0, grows with registrations (80% of fees)
                    "max_participants": 32,
                    "current_participants": 0,
                    "registered_users": [],
                    "contestants": [],
                    "start_date": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                    "rounds": [],
                    "created_at": datetime.now(timezone.utc).isoformat()
                })
        if sample_tournaments:
            await db.tournaments.insert_many(sample_tournaments)
            tournaments = sample_tournaments
    return tournaments

@api_router.get("/tournaments/check-rounds")
async def check_and_advance_rounds():
    """Check all active tournaments and advance rounds if time has expired (call periodically)"""
    active_statuses = ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]
    tournaments = await db.tournaments.find({"status": {"$in": active_statuses}}, {"_id": 0}).to_list(100)
    
    results = []
    now = datetime.now(timezone.utc)
    
    for t in tournaments:
        if t.get("round_end_time"):
            end_time = datetime.fromisoformat(t["round_end_time"].replace('Z', '+00:00'))
            if now > end_time:
                try:
                    # Auto-advance this tournament
                    result = await advance_tournament_round(t["id"])
                    results.append({"tournament_id": t["id"], "result": result})
                except Exception as e:
                    results.append({"tournament_id": t["id"], "error": str(e)})
    
    return {"checked": len(tournaments), "advanced": results}

@api_router.get("/tournaments/{tournament_id}")
async def get_tournament(tournament_id: str):
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    # Add category slug for frontend use
    if tournament.get("category_id"):
        category = await db.categories.find_one({"id": tournament["category_id"]}, {"_id": 0, "slug": 1})
        if category:
            tournament["category_slug"] = category.get("slug")
    
    return tournament

@api_router.post("/tournaments/{tournament_id}/register")
async def register_for_tournament(tournament_id: str, user: dict = Depends(get_current_user)):
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    if tournament["status"] != "registration":
        raise HTTPException(status_code=400, detail="Registration is closed")
    
    if tournament["current_participants"] >= tournament["max_participants"]:
        raise HTTPException(status_code=400, detail="Tournament is full")
    
    if user["id"] in tournament.get("registered_users", []):
        raise HTTPException(status_code=400, detail="Already registered")
    
    if user.get("wallet_balance", 0) < tournament["registration_fee"]:
        raise HTTPException(status_code=400, detail="Insufficient balance. Please top up your wallet.")
    
    # Calculate fee split: 20% platform, 80% to prize pool
    registration_fee = tournament["registration_fee"]
    platform_cut = registration_fee * PLATFORM_FEE_PERCENT
    prize_pool_contribution = registration_fee - platform_cut
    
    # Deduct fee and register
    await db.users.update_one(
        {"id": user["id"]},
        {"$inc": {"wallet_balance": -registration_fee}, "$set": {"is_contestant": True}}
    )
    
    # Add contestant entry with user details
    contestant_entry = {
        "user_id": user["id"],
        "display_name": user["display_name"],
        "avatar_url": user.get("avatar_url"),
        "votes": 0,
        "gifts": 0,
        "status": "active",
        "current_video_url": None,  # Video for current round
        "video_history": []  # History of videos used in each round
    }
    
    new_participant_count = tournament["current_participants"] + 1
    
    await db.tournaments.update_one(
        {"id": tournament_id},
        {
            "$inc": {"current_participants": 1, "prize_pool": prize_pool_contribution},
            "$push": {"registered_users": user["id"], "contestants": contestant_entry}
        }
    )
    
    # Record platform revenue
    await db.platform_revenue.insert_one({
        "id": str(uuid.uuid4()),
        "type": "registration_fee",
        "tournament_id": tournament_id,
        "user_id": user["id"],
        "amount": platform_cut,
        "original_amount": registration_fee,
        "created_at": datetime.now(timezone.utc).isoformat()
    })
    
    # Process referral bonus if user was referred and this is their first tournament
    referral = await db.referrals.find_one({
        "referee_id": user["id"],
        "status": "registered",
        "bonus_paid": False
    }, {"_id": 0})
    
    if referral:
        # Award bonus to referrer
        await db.users.update_one(
            {"id": referral["referrer_id"]},
            {"$inc": {"wallet_balance": REFERRAL_BONUS, "referral_earnings": REFERRAL_BONUS, "referral_count": 1}}
        )
        # Update referral status
        await db.referrals.update_one(
            {"id": referral["id"]},
            {"$set": {"status": "tournament_joined", "bonus_paid": True, "paid_at": datetime.now(timezone.utc).isoformat()}}
        )
        logger.info(f"Referral bonus of {REFERRAL_BONUS} coins paid to user {referral['referrer_id']} for referring {user['id']}")
    
    # Check if tournament is now full - auto-start Round 1
    if new_participant_count >= tournament["max_participants"]:
        await start_tournament_round(tournament_id, 1)
    
    spots_remaining = tournament["max_participants"] - new_participant_count
    return {
        "message": "Successfully registered", 
        "fee_paid": registration_fee, 
        "platform_fee": platform_cut,
        "spots_remaining": spots_remaining,
        "tournament_starting": new_participant_count >= tournament["max_participants"]
    }

async def start_tournament_round(tournament_id: str, round_number: int, semi_final_losers: List[dict] = None):
    """Start a new tournament round with bracket matchups and 24-hour voting period"""
    import random
    
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        return
    
    round_config = next((r for r in BRACKET_ROUNDS if r["round"] == round_number), None)
    if not round_config:
        return
    
    now = datetime.now(timezone.utc)
    round_end = now + timedelta(hours=ROUND_DURATION_HOURS)
    
    # Get active contestants
    if round_number == 1:
        contestants = tournament.get("contestants", [])
        # Shuffle contestants randomly for initial bracket
        random.shuffle(contestants)
    else:
        # Get contestants who won their previous matchups
        contestants = [c for c in tournament.get("contestants", []) if c.get("status") == "active"]
    
    # Reset votes for this round
    for c in contestants:
        c["round_votes"] = 0
    
    # Create head-to-head matchups
    matchups = []
    
    # Special handling for Finals round (round 5) - includes 3rd place match
    if round_number == 5 and semi_final_losers and len(semi_final_losers) >= 2:
        # Create Finals matchup (for 1st and 2nd place)
        if len(contestants) >= 2:
            finals_matchup = {
                "id": str(uuid.uuid4()),
                "bracket_position": 0,
                "match_type": "finals",
                "match_label": "Championship Final",
                "contestant_a": {
                    "user_id": contestants[0]["user_id"],
                    "display_name": contestants[0]["display_name"],
                    "avatar_url": contestants[0].get("avatar_url"),
                    "video_url": contestants[0].get("current_video_url"),
                    "votes": 0
                },
                "contestant_b": {
                    "user_id": contestants[1]["user_id"],
                    "display_name": contestants[1]["display_name"],
                    "avatar_url": contestants[1].get("avatar_url"),
                    "video_url": contestants[1].get("current_video_url"),
                    "votes": 0
                },
                "winner_id": None,
                "status": "active"
            }
            matchups.append(finals_matchup)
        
        # Create 3rd Place Match
        third_place_matchup = {
            "id": str(uuid.uuid4()),
            "bracket_position": 1,
            "match_type": "third_place",
            "match_label": "3rd Place Match",
            "contestant_a": {
                "user_id": semi_final_losers[0]["user_id"],
                "display_name": semi_final_losers[0]["display_name"],
                "avatar_url": semi_final_losers[0].get("avatar_url"),
                "video_url": semi_final_losers[0].get("current_video_url"),
                "votes": 0
            },
            "contestant_b": {
                "user_id": semi_final_losers[1]["user_id"],
                "display_name": semi_final_losers[1]["display_name"],
                "avatar_url": semi_final_losers[1].get("avatar_url"),
                "video_url": semi_final_losers[1].get("current_video_url"),
                "votes": 0
            },
            "winner_id": None,
            "status": "active"
        }
        matchups.append(third_place_matchup)
        
        # Re-activate semi-final losers for 3rd place match
        all_contestants = tournament.get("contestants", [])
        for c in all_contestants:
            if c["user_id"] in [semi_final_losers[0]["user_id"], semi_final_losers[1]["user_id"]]:
                c["status"] = "third_place_match"
                c["round_votes"] = 0
        contestants = all_contestants
    else:
        # Normal matchup creation for other rounds
        for i in range(0, len(contestants), 2):
            if i + 1 < len(contestants):
                matchup_id = str(uuid.uuid4())
                matchup = {
                    "id": matchup_id,
                    "bracket_position": i // 2,
                    "match_type": "standard",
                    "contestant_a": {
                        "user_id": contestants[i]["user_id"],
                        "display_name": contestants[i]["display_name"],
                        "avatar_url": contestants[i].get("avatar_url"),
                        "video_url": contestants[i].get("current_video_url"),
                        "votes": 0
                    },
                    "contestant_b": {
                        "user_id": contestants[i + 1]["user_id"],
                        "display_name": contestants[i + 1]["display_name"],
                        "avatar_url": contestants[i + 1].get("avatar_url"),
                        "video_url": contestants[i + 1].get("current_video_url"),
                        "votes": 0
                    },
                    "winner_id": None,
                    "status": "active"
                }
                matchups.append(matchup)
    
    # Create round record
    round_data = {
        "round_number": round_number,
        "name": round_config["name"],
        "matchups": matchups,
        "start_time": now.isoformat(),
        "end_time": round_end.isoformat(),
        "status": "active"
    }
    
    status_map = {1: "round_1", 2: "round_2", 3: "quarter_finals", 4: "semi_finals", 5: "finals"}
    
    # Generate full bracket structure for visualization (only on round 1)
    bracket_structure = tournament.get("bracket", [])
    if round_number == 1:
        bracket_structure = generate_bracket_structure(contestants)
    
    await db.tournaments.update_one(
        {"id": tournament_id},
        {
            "$set": {
                "status": status_map.get(round_number, f"round_{round_number}"),
                "current_round": round_number,
                "round_end_time": round_end.isoformat(),
                "contestants": contestants,
                "current_matchups": matchups,
                "bracket": bracket_structure
            },
            "$push": {"rounds": round_data}
        }
    )
    
    logger.info(f"Tournament {tournament_id} started {round_config['name']} with {len(matchups)} matchups - ends at {round_end.isoformat()}")

def generate_bracket_structure(contestants: List[dict]) -> List[dict]:
    """Generate the full bracket structure for visualization
    
    Structure for 32 contestants:
    - Round 1: 16 matchups (positions 0-15)
    - Round 2: 8 matchups (positions 16-23) - winners of [0,1], [2,3], etc.
    - Quarter Finals: 4 matchups (positions 24-27)
    - Semi Finals: 2 matchups (positions 28-29)
    - Finals: 1 matchup (position 30)
    """
    bracket = []
    
    # Round 1 - 16 matchups
    for i in range(0, 32, 2):
        position = i // 2
        bracket.append({
            "position": position,
            "round": 1,
            "contestant_a": contestants[i] if i < len(contestants) else None,
            "contestant_b": contestants[i + 1] if i + 1 < len(contestants) else None,
            "winner": None,
            "next_position": 16 + (position // 2),  # Where winner goes
            "side": "a" if position % 2 == 0 else "b"  # Which slot in next matchup
        })
    
    # Round 2 - 8 matchups (positions 16-23)
    for i in range(8):
        bracket.append({
            "position": 16 + i,
            "round": 2,
            "contestant_a": None,  # To be filled by winner of positions i*2 and i*2+1
            "contestant_b": None,
            "winner": None,
            "next_position": 24 + (i // 2),
            "side": "a" if i % 2 == 0 else "b",
            "feeds_from": [i * 2, i * 2 + 1]  # Which round 1 matchups feed into this
        })
    
    # Quarter Finals - 4 matchups (positions 24-27)
    for i in range(4):
        bracket.append({
            "position": 24 + i,
            "round": 3,
            "contestant_a": None,
            "contestant_b": None,
            "winner": None,
            "next_position": 28 + (i // 2),
            "side": "a" if i % 2 == 0 else "b",
            "feeds_from": [16 + i * 2, 16 + i * 2 + 1]
        })
    
    # Semi Finals - 2 matchups (positions 28-29)
    for i in range(2):
        bracket.append({
            "position": 28 + i,
            "round": 4,
            "contestant_a": None,
            "contestant_b": None,
            "winner": None,
            "loser": None,  # Track losers for 3rd place determination
            "next_position": 30,
            "side": "a" if i == 0 else "b",
            "feeds_from": [24 + i * 2, 24 + i * 2 + 1]
        })
    
    # Finals - 1 matchup (position 30)
    bracket.append({
        "position": 30,
        "round": 5,
        "contestant_a": None,
        "contestant_b": None,
        "winner": None,  # 1st place
        "loser": None,   # 2nd place
        "feeds_from": [28, 29]
    })
    
    return bracket

@api_router.get("/tournaments/{tournament_id}/bracket")
async def get_tournament_bracket(tournament_id: str):
    """Get full tournament bracket with matchups and structure"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    # Calculate time remaining in current round
    time_remaining = None
    if tournament.get("round_end_time"):
        end_time = datetime.fromisoformat(tournament["round_end_time"].replace('Z', '+00:00'))
        now = datetime.now(timezone.utc)
        if end_time > now:
            time_remaining = int((end_time - now).total_seconds())
    
    spots_remaining = tournament["max_participants"] - tournament.get("current_participants", 0)
    
    # Get round name
    current_round = tournament.get("current_round")
    round_name = None
    if current_round:
        round_config = next((r for r in BRACKET_ROUNDS if r["round"] == current_round), None)
        if round_config:
            round_name = round_config["name"]
    
    return {
        "tournament_id": tournament_id,
        "name": tournament["name"],
        "status": tournament["status"],
        "current_round": current_round,
        "round_name": round_name,
        "round_end_time": tournament.get("round_end_time"),
        "time_remaining_seconds": time_remaining,
        "spots_remaining": spots_remaining,
        "max_participants": tournament["max_participants"],
        "current_participants": tournament.get("current_participants", 0),
        "contestants": tournament.get("contestants", []),
        "current_matchups": tournament.get("current_matchups", []),
        "bracket": tournament.get("bracket", []),
        "rounds": tournament.get("rounds", []),
        "winners": tournament.get("winners", []),
        "prize_pool": tournament.get("prize_pool", 0)
    }

# ============== CONTESTANT VIDEO MANAGEMENT ==============

class ContestantVideoUpdate(BaseModel):
    video_url: Optional[str] = None  # URL if using existing video
    use_previous: bool = False  # True to reuse previous round's video

@api_router.get("/tournaments/{tournament_id}/my-video")
async def get_my_tournament_video(tournament_id: str, user: dict = Depends(get_current_user)):
    """Get contestant's current video and video history for a tournament"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    # Find contestant
    contestant = next((c for c in tournament.get("contestants", []) if c["user_id"] == user["id"]), None)
    if not contestant:
        raise HTTPException(status_code=404, detail="You are not a contestant in this tournament")
    
    current_round = tournament.get("current_round", 1)
    
    # Get previous video (from last round's history)
    previous_video = None
    video_history = contestant.get("video_history", [])
    if video_history:
        # Get the most recent video
        previous_video = video_history[-1] if video_history else None
    
    return {
        "current_video_url": contestant.get("current_video_url"),
        "previous_video": previous_video,
        "video_history": video_history,
        "current_round": current_round,
        "can_change_video": tournament["status"] in ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]
    }

@api_router.post("/tournaments/{tournament_id}/set-video")
async def set_tournament_video(
    tournament_id: str,
    use_previous: bool = Form(False),
    video: Optional[UploadFile] = File(None),
    video_url: Optional[str] = Form(None),
    user: dict = Depends(get_current_user)
):
    """Set or update contestant's video for current tournament round"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    if tournament["status"] not in ["registration", "round_1", "round_2", "quarter_finals", "semi_finals", "finals"]:
        raise HTTPException(status_code=400, detail="Cannot change video at this stage")
    
    # Find contestant
    contestants = tournament.get("contestants", [])
    contestant_idx = next((i for i, c in enumerate(contestants) if c["user_id"] == user["id"]), None)
    if contestant_idx is None:
        raise HTTPException(status_code=404, detail="You are not a contestant in this tournament")
    
    contestant = contestants[contestant_idx]
    current_round = tournament.get("current_round", 0)
    
    new_video_url = None
    video_source = None
    
    if use_previous:
        # Use video from previous round
        video_history = contestant.get("video_history", [])
        if not video_history:
            raise HTTPException(status_code=400, detail="No previous video available")
        new_video_url = video_history[-1].get("video_url")
        video_source = "previous_round"
    elif video:
        # Upload new video
        if video.content_type not in ALLOWED_VIDEO_TYPES:
            raise HTTPException(status_code=400, detail="Invalid video format. Allowed: MP4, WebM, MOV, AVI")
        
        video_contents = await video.read()
        if len(video_contents) > MAX_VIDEO_SIZE:
            raise HTTPException(status_code=400, detail=f"Video too large. Maximum size is {MAX_VIDEO_SIZE // (1024*1024)}MB")
        
        video_ext = video.filename.split('.')[-1] if '.' in video.filename else 'mp4'
        video_id = str(uuid.uuid4())
        video_filename = f"tournament_{tournament_id}_{user['id']}_{video_id}.{video_ext}"
        video_filepath = UPLOAD_DIR / "videos" / video_filename
        
        async with aiofiles.open(video_filepath, 'wb') as f:
            await f.write(video_contents)
        
        new_video_url = f"/api/uploads/videos/{video_filename}"
        video_source = "new_upload"
    elif video_url:
        # Use provided URL (external video)
        new_video_url = video_url
        video_source = "external_url"
    else:
        raise HTTPException(status_code=400, detail="Must provide a video file, video URL, or choose to use previous video")
    
    # Update contestant's current video
    contestants[contestant_idx]["current_video_url"] = new_video_url
    
    # Add to video history if it's a new round entry
    video_history = contestants[contestant_idx].get("video_history", [])
    video_entry = {
        "round": current_round,
        "video_url": new_video_url,
        "source": video_source,
        "uploaded_at": datetime.now(timezone.utc).isoformat()
    }
    
    # Check if we already have an entry for this round
    existing_round_idx = next((i for i, v in enumerate(video_history) if v.get("round") == current_round), None)
    if existing_round_idx is not None:
        video_history[existing_round_idx] = video_entry
    else:
        video_history.append(video_entry)
    
    contestants[contestant_idx]["video_history"] = video_history
    
    # Update in database
    await db.tournaments.update_one(
        {"id": tournament_id},
        {"$set": {"contestants": contestants}}
    )
    
    # Also update the current matchups if they exist
    current_matchups = tournament.get("current_matchups", [])
    for matchup in current_matchups:
        if matchup["contestant_a"]["user_id"] == user["id"]:
            matchup["contestant_a"]["video_url"] = new_video_url
        elif matchup["contestant_b"]["user_id"] == user["id"]:
            matchup["contestant_b"]["video_url"] = new_video_url
    
    if current_matchups:
        await db.tournaments.update_one(
            {"id": tournament_id},
            {"$set": {"current_matchups": current_matchups}}
        )
    
    logger.info(f"Contestant {user['id']} set video for tournament {tournament_id} round {current_round}: {video_source}")
    
    return {
        "message": "Video updated successfully",
        "video_url": new_video_url,
        "source": video_source,
        "round": current_round
    }

@api_router.get("/tournaments/{tournament_id}/contestant-videos")
async def get_contestant_videos(tournament_id: str):
    """Get all contestants' current videos for a tournament (public)"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    contestants = tournament.get("contestants", [])
    
    # Return contestant info with their current videos
    contestant_videos = []
    for c in contestants:
        if c.get("status") in ["active", "pending_third_place"]:
            contestant_videos.append({
                "user_id": c["user_id"],
                "display_name": c["display_name"],
                "avatar_url": c.get("avatar_url"),
                "current_video_url": c.get("current_video_url"),
                "status": c.get("status")
            })
    
    return {
        "tournament_id": tournament_id,
        "current_round": tournament.get("current_round"),
        "contestants": contestant_videos
    }

@api_router.post("/tournaments/{tournament_id}/vote")
async def vote_in_tournament(tournament_id: str, matchup_id: str, contestant_id: str, user: dict = Depends(get_current_user)):
    """Vote for a contestant in a specific matchup"""
    # Check if user has verified phone
    if not user.get("phone_verified", False):
        raise HTTPException(status_code=403, detail="Phone verification required to vote")
    
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    if tournament["status"] not in ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]:
        raise HTTPException(status_code=400, detail="Tournament is not in an active voting round")
    
    # Check if round has ended
    if tournament.get("round_end_time"):
        end_time = datetime.fromisoformat(tournament["round_end_time"].replace('Z', '+00:00'))
        if datetime.now(timezone.utc) > end_time:
            raise HTTPException(status_code=400, detail="Voting period has ended for this round")
    
    # Find the matchup
    matchups = tournament.get("current_matchups", [])
    matchup = next((m for m in matchups if m["id"] == matchup_id), None)
    if not matchup:
        raise HTTPException(status_code=404, detail="Matchup not found")
    
    if matchup["status"] != "active":
        raise HTTPException(status_code=400, detail="This matchup is no longer active")
    
    # Verify contestant is in this matchup
    valid_contestants = [matchup["contestant_a"]["user_id"], matchup["contestant_b"]["user_id"]]
    if contestant_id not in valid_contestants:
        raise HTTPException(status_code=400, detail="Contestant is not in this matchup")
    
    # Check if user already voted in this matchup
    existing_vote = await db.tournament_votes.find_one({
        "user_id": user["id"],
        "matchup_id": matchup_id
    })
    if existing_vote:
        raise HTTPException(status_code=400, detail="You have already voted in this matchup")
    
    # Cannot vote for yourself
    if user["id"] == contestant_id:
        raise HTTPException(status_code=400, detail="You cannot vote for yourself")
    
    # Record vote
    await db.tournament_votes.insert_one({
        "id": str(uuid.uuid4()),
        "tournament_id": tournament_id,
        "round": tournament.get("current_round", 1),
        "matchup_id": matchup_id,
        "user_id": user["id"],
        "contestant_id": contestant_id,
        "created_at": datetime.now(timezone.utc).isoformat()
    })
    
    # Update vote count in matchup
    for m in matchups:
        if m["id"] == matchup_id:
            if contestant_id == m["contestant_a"]["user_id"]:
                m["contestant_a"]["votes"] = m["contestant_a"].get("votes", 0) + 1
            else:
                m["contestant_b"]["votes"] = m["contestant_b"].get("votes", 0) + 1
            break
    
    await db.tournaments.update_one(
        {"id": tournament_id},
        {"$set": {"current_matchups": matchups}}
    )
    
    return {"message": "Vote cast successfully", "matchup_id": matchup_id, "contestant_id": contestant_id}

@api_router.get("/tournaments/{tournament_id}/my-votes")
async def check_tournament_votes(tournament_id: str, user: dict = Depends(get_current_user)):
    """Check which matchups user has voted in for current round"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    current_round = tournament.get("current_round", 1)
    current_matchups = tournament.get("current_matchups", [])
    matchup_ids = [m["id"] for m in current_matchups]
    
    votes = await db.tournament_votes.find({
        "user_id": user["id"],
        "matchup_id": {"$in": matchup_ids}
    }, {"_id": 0}).to_list(100)
    
    voted_matchups = {v["matchup_id"]: v["contestant_id"] for v in votes}
    
    return {
        "current_round": current_round,
        "voted_matchups": voted_matchups,
        "total_matchups": len(current_matchups),
        "votes_cast": len(votes)
    }

@api_router.post("/tournaments/{tournament_id}/advance-round")
async def advance_tournament_round(tournament_id: str):
    """Process round completion - determine matchup winners and advance to next round"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    if tournament["status"] not in ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]:
        raise HTTPException(status_code=400, detail="Tournament is not in an active round")
    
    # Check if round has ended
    if tournament.get("round_end_time"):
        end_time = datetime.fromisoformat(tournament["round_end_time"].replace('Z', '+00:00'))
        if datetime.now(timezone.utc) < end_time:
            time_left = int((end_time - datetime.now(timezone.utc)).total_seconds())
            raise HTTPException(status_code=400, detail=f"Round has not ended yet. {time_left} seconds remaining.")
    
    current_round = tournament.get("current_round", 1)
    matchups = tournament.get("current_matchups", [])
    contestants = tournament.get("contestants", [])
    bracket = tournament.get("bracket", [])
    
    # Determine winners for each matchup
    winners = []
    losers = []
    
    for matchup in matchups:
        a = matchup["contestant_a"]
        b = matchup["contestant_b"]
        
        # Winner is contestant with more votes
        # Tiebreaker: contestant with more total gifts
        a_gifts = next((c.get("gifts", 0) for c in contestants if c["user_id"] == a["user_id"]), 0)
        b_gifts = next((c.get("gifts", 0) for c in contestants if c["user_id"] == b["user_id"]), 0)
        
        if a["votes"] > b["votes"]:
            winner = a
            loser = b
        elif b["votes"] > a["votes"]:
            winner = b
            loser = a
        else:
            # Tiebreaker by gifts
            if a_gifts >= b_gifts:
                winner = a
                loser = b
            else:
                winner = b
                loser = a
        
        matchup["winner_id"] = winner["user_id"]
        matchup["status"] = "completed"
        winners.append(winner)
        losers.append(loser)
        
        # Update bracket structure
        for slot in bracket:
            if slot["round"] == current_round:
                if slot.get("contestant_a") and slot["contestant_a"]["user_id"] == a["user_id"]:
                    slot["winner"] = winner
                    slot["loser"] = loser
                elif slot.get("contestant_b") and slot["contestant_b"]["user_id"] == a["user_id"]:
                    slot["winner"] = winner
                    slot["loser"] = loser
    
    # Update contestant statuses (don't eliminate semi-final losers yet if going to finals)
    loser_ids = [loser_entry["user_id"] for loser_entry in losers]
    
    # For semi-finals, mark losers as "pending_third_place" instead of eliminated
    if current_round == 4:
        for c in contestants:
            if c["user_id"] in loser_ids:
                c["status"] = "pending_third_place"
                c["eliminated_round"] = current_round
    else:
        for c in contestants:
            if c["user_id"] in loser_ids:
                c["status"] = "eliminated"
                c["eliminated_round"] = current_round
    
    # Update the round as completed in rounds history
    rounds = tournament.get("rounds", [])
    for r in rounds:
        if r["round_number"] == current_round:
            r["status"] = "completed"
            r["matchups"] = matchups
            break
    
    # Check if this was the finals (with 2 matchups: championship + 3rd place)
    if current_round == 5:
        # Tournament complete! Process both matchups
        finals_matchup = next((m for m in matchups if m.get("match_type") == "finals"), matchups[0] if matchups else None)
        third_place_matchup = next((m for m in matchups if m.get("match_type") == "third_place"), matchups[1] if len(matchups) > 1 else None)
        
        # Determine 1st and 2nd from finals matchup
        first_place = None
        second_place = None
        if finals_matchup:
            if finals_matchup.get("winner_id") == finals_matchup["contestant_a"]["user_id"]:
                first_place = finals_matchup["contestant_a"]
                second_place = finals_matchup["contestant_b"]
            else:
                first_place = finals_matchup["contestant_b"]
                second_place = finals_matchup["contestant_a"]
        
        # Determine 3rd from 3rd place matchup
        third_place = None
        fourth_place = None
        if third_place_matchup:
            if third_place_matchup.get("winner_id") == third_place_matchup["contestant_a"]["user_id"]:
                third_place = third_place_matchup["contestant_a"]
                fourth_place = third_place_matchup["contestant_b"]
            else:
                third_place = third_place_matchup["contestant_b"]
                fourth_place = third_place_matchup["contestant_a"]
        
        # Build winners list
        tournament_winners = []
        prize_pool = tournament.get("prize_pool", 0)
        prize_distribution = [0.5, 0.3, 0.2]  # 50%, 30%, 20%
        
        for i, winner_data in enumerate([first_place, second_place, third_place]):
            if winner_data:
                prize_amount = prize_pool * prize_distribution[i]
                winner_entry = {
                    "user_id": winner_data["user_id"],
                    "display_name": winner_data["display_name"],
                    "avatar_url": winner_data.get("avatar_url"),
                    "rank": i + 1,
                    "prize_won": prize_amount
                }
                tournament_winners.append(winner_entry)
                
                # Credit prize to user
                await db.users.update_one(
                    {"id": winner_data["user_id"]},
                    {"$inc": {"wallet_balance": prize_amount, "total_wins": 1 if i == 0 else 0}}
                )
                
                # Update contestant status
                for c in contestants:
                    if c["user_id"] == winner_data["user_id"]:
                        c["status"] = "winner"
                        c["rank"] = i + 1
                        c["prize_won"] = prize_amount
        
        # Mark 4th place
        if fourth_place:
            for c in contestants:
                if c["user_id"] == fourth_place["user_id"]:
                    c["status"] = "eliminated"
                    c["rank"] = 4
        
        await db.tournaments.update_one(
            {"id": tournament_id},
            {
                "$set": {
                    "status": "completed",
                    "contestants": contestants,
                    "rounds": rounds,
                    "bracket": bracket,
                    "winners": tournament_winners,
                    "completed_at": datetime.now(timezone.utc).isoformat()
                },
                "$unset": {"round_end_time": "", "current_round": "", "current_matchups": ""}
            }
        )
        
        # Generate tournament highlights automatically
        try:
            await generate_tournament_highlights(tournament_id)
            logger.info(f"Tournament {tournament_id} completed and highlights generated")
        except Exception as e:
            logger.error(f"Failed to generate highlights for tournament {tournament_id}: {str(e)}")
        
        return {
            "message": "Tournament completed!",
            "winners": tournament_winners
        }
    elif current_round == 4:
        # Semi-finals completed - pass losers to finals for 3rd place match
        semi_final_losers = losers  # These will compete for 3rd place
        
        # Prepare for finals
        await db.tournaments.update_one(
            {"id": tournament_id},
            {"$set": {"contestants": contestants, "rounds": rounds, "bracket": bracket}}
        )
        
        # Start finals with semi-final losers for 3rd place match
        await start_tournament_round(tournament_id, 5, semi_final_losers)
        
        return {
            "message": "Semi-Finals completed. Starting Finals with Championship and 3rd Place matches!",
            "finalists": [{"user_id": w["user_id"], "display_name": w["display_name"]} for w in winners],
            "third_place_match": [{"user_id": loser["user_id"], "display_name": loser["display_name"]} for loser in losers],
            "next_round": 5,
            "next_round_name": "Finals"
        }
    else:
        # Prepare for next round (rounds 1-3)
        await db.tournaments.update_one(
            {"id": tournament_id},
            {"$set": {"contestants": contestants, "rounds": rounds, "bracket": bracket}}
        )
        
        # Start next round
        next_round = current_round + 1
        await start_tournament_round(tournament_id, next_round)
        
        round_config = next((r for r in BRACKET_ROUNDS if r["round"] == next_round), None)
        next_round_name = round_config["name"] if round_config else f"Round {next_round}"
        
        return {
            "message": f"Round completed. Starting {next_round_name}",
            "winners": [{"user_id": w["user_id"], "display_name": w["display_name"]} for w in winners],
            "eliminated": [{"user_id": elim["user_id"], "display_name": elim["display_name"]} for elim in losers],
            "next_round": next_round,
            "next_round_name": next_round_name
        }

# ============== BATTLES ==============

@api_router.get("/battles", response_model=List[BattleResponse])
async def get_battles(tournament_id: Optional[str] = None, status: str = "active"):
    query = {"status": status}
    if tournament_id:
        query["tournament_id"] = tournament_id
    battles = await db.battles.find(query, {"_id": 0}).to_list(100)
    return battles

@api_router.get("/battles/{battle_id}", response_model=BattleResponse)
async def get_battle(battle_id: str):
    battle = await db.battles.find_one({"id": battle_id}, {"_id": 0})
    if not battle:
        raise HTTPException(status_code=404, detail="Battle not found")
    return battle

@api_router.get("/battles/featured/current")
async def get_featured_battle():
    # Get a featured/active battle
    battle = await db.battles.find_one({"status": "active"}, {"_id": 0})
    if battle:
        return battle
    
    # Create a demo battle if none exists
    competitions = await db.competitions.find({"status": "active"}, {"_id": 0}).limit(2).to_list(2)
    if len(competitions) >= 2:
        battle_id = str(uuid.uuid4())
        battle = {
            "id": battle_id,
            "tournament_id": "demo",
            "round_number": 1,
            "contestant_a": {
                "id": competitions[0]["contestant_id"],
                "name": competitions[0]["contestant_name"],
                "avatar": competitions[0].get("contestant_avatar"),
                "video_url": competitions[0]["video_url"],
                "competition_id": competitions[0]["id"]
            },
            "contestant_b": {
                "id": competitions[1]["contestant_id"],
                "name": competitions[1]["contestant_name"],
                "avatar": competitions[1].get("contestant_avatar"),
                "video_url": competitions[1]["video_url"],
                "competition_id": competitions[1]["id"]
            },
            "winner_id": None,
            "status": "active",
            "votes_a": 0,
            "votes_b": 0,
            "end_time": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        }
        await db.battles.insert_one(battle)
        return battle
    
    return None

# ============== VOTING ==============

@api_router.post("/votes")
async def cast_vote(data: VoteCreate, user: dict = Depends(get_current_user)):
    # Check if user has verified phone number
    if not user.get("phone_verified", False):
        raise HTTPException(
            status_code=403, 
            detail="Phone verification required to vote. Please verify your phone number first."
        )
    
    battle = await db.battles.find_one({"id": data.battle_id}, {"_id": 0})
    if not battle:
        raise HTTPException(status_code=404, detail="Battle not found")
    
    if battle["status"] != "active":
        raise HTTPException(status_code=400, detail="Battle is not active")
    
    # Check if user already voted
    existing_vote = await db.votes.find_one({"battle_id": data.battle_id, "user_id": user["id"]})
    if existing_vote:
        raise HTTPException(status_code=400, detail="You have already voted in this battle")
    
    # Validate contestant
    if data.contestant_id not in [battle["contestant_a"]["id"], battle["contestant_b"]["id"]]:
        raise HTTPException(status_code=400, detail="Invalid contestant")
    
    vote = {
        "id": str(uuid.uuid4()),
        "battle_id": data.battle_id,
        "user_id": user["id"],
        "contestant_id": data.contestant_id,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.votes.insert_one(vote)
    
    # Update vote count
    vote_field = "votes_a" if data.contestant_id == battle["contestant_a"]["id"] else "votes_b"
    await db.battles.update_one({"id": data.battle_id}, {"$inc": {vote_field: 1}})
    
    # Update user stats
    await db.users.update_one({"id": data.contestant_id}, {"$inc": {"total_votes_received": 1}})
    
    return {"message": "Vote cast successfully"}

@api_router.get("/votes/check/{battle_id}")
async def check_vote(battle_id: str, user: dict = Depends(get_current_user)):
    vote = await db.votes.find_one({"battle_id": battle_id, "user_id": user["id"]}, {"_id": 0})
    return {
        "has_voted": vote is not None, 
        "voted_for": vote.get("contestant_id") if vote else None,
        "phone_verified": user.get("phone_verified", False)
    }

# ============== GIFTS ==============

@api_router.get("/gifts", response_model=List[GiftResponse])
async def get_gifts():
    gifts = await db.gifts.find({}, {"_id": 0}).to_list(100)
    if not gifts:
        default_gifts = [
            {"id": str(uuid.uuid4()), "name": "Rose", "icon": "🌹", "price": 10, "animation_type": "float"},
            {"id": str(uuid.uuid4()), "name": "Fire", "icon": "🔥", "price": 50, "animation_type": "burst"},
            {"id": str(uuid.uuid4()), "name": "Diamond", "icon": "💎", "price": 100, "animation_type": "sparkle"},
            {"id": str(uuid.uuid4()), "name": "Crown", "icon": "👑", "price": 500, "animation_type": "glow"},
            {"id": str(uuid.uuid4()), "name": "Rocket", "icon": "🚀", "price": 1000, "animation_type": "launch"},
            {"id": str(uuid.uuid4()), "name": "Trophy", "icon": "🏆", "price": 5000, "animation_type": "celebration"},
        ]
        await db.gifts.insert_many(default_gifts)
        gifts = default_gifts
    return gifts

@api_router.post("/gifts/send")
async def send_gift(data: SendGiftRequest, user: dict = Depends(get_current_user)):
    gift = await db.gifts.find_one({"id": data.gift_id}, {"_id": 0})
    if not gift:
        raise HTTPException(status_code=404, detail="Gift not found")
    
    if user.get("wallet_balance", 0) < gift["price"]:
        raise HTTPException(status_code=400, detail="Insufficient balance")
    
    # Calculate split: 20% platform, 80% to recipient
    gift_price = gift["price"]
    platform_cut = gift_price * PLATFORM_FEE_PERCENT
    recipient_amount = gift_price - platform_cut
    
    # Deduct from sender and increment total gifts given
    await db.users.update_one(
        {"id": user["id"]}, 
        {"$inc": {"wallet_balance": -gift_price, "total_gifts_given": 1}}
    )
    
    # Add to recipient (80% of gift value) and increment total gifts received
    await db.users.update_one(
        {"id": data.recipient_id}, 
        {"$inc": {"wallet_balance": recipient_amount, "total_gifts_received": 1}}
    )
    
    # Record the gift
    gift_record = {
        "id": str(uuid.uuid4()),
        "gift_id": data.gift_id,
        "gift_name": gift["name"],
        "gift_icon": gift["icon"],
        "sender_id": user["id"],
        "recipient_id": data.recipient_id,
        "competition_id": data.competition_id,
        "battle_id": data.battle_id,
        "tournament_id": data.tournament_id,
        "amount": gift_price,
        "recipient_amount": recipient_amount,
        "platform_fee": platform_cut,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.gift_records.insert_one(gift_record)
    
    # Record platform revenue
    await db.platform_revenue.insert_one({
        "id": str(uuid.uuid4()),
        "type": "gift_fee",
        "gift_id": data.gift_id,
        "sender_id": user["id"],
        "recipient_id": data.recipient_id,
        "amount": platform_cut,
        "original_amount": gift_price,
        "created_at": datetime.now(timezone.utc).isoformat()
    })
    
    # Update competition gift count if applicable
    if data.competition_id:
        await db.competitions.update_one({"id": data.competition_id}, {"$inc": {"gift_count": 1}})
    
    # Update tournament contestant gift count if applicable
    if data.tournament_id:
        tournament = await db.tournaments.find_one({"id": data.tournament_id}, {"_id": 0})
        if tournament and tournament.get("status") in ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]:
            contestants = tournament.get("contestants", [])
            for c in contestants:
                if c["user_id"] == data.recipient_id:
                    c["gifts"] = c.get("gifts", 0) + 1
                    break
            await db.tournaments.update_one(
                {"id": data.tournament_id},
                {"$set": {"contestants": contestants}}
            )
    
    # Get updated user to return new badge status
    updated_user = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    new_badge = get_gifter_badge(updated_user.get("total_gifts_given", 1))
    
    return {
        "message": "Gift sent successfully", 
        "gift": gift["name"], 
        "recipient_received": recipient_amount,
        "sender_badge": new_badge
    }

@api_router.get("/gifter-badges")
async def get_gifter_badge_tiers():
    """Get all gifter badge tiers with requirements"""
    return {
        "tiers": GIFTER_BADGES,
        "description": "Send gifts to level up your Gifter Badge!"
    }

@api_router.get("/gifter-leaderboard")
async def get_gifter_leaderboard(limit: int = 10):
    """Get top gifters leaderboard"""
    top_gifters = await db.users.find(
        {"total_gifts_given": {"$gt": 0}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "total_gifts_given": 1}
    ).sort("total_gifts_given", -1).limit(limit).to_list(limit)
    
    # Add badge info to each user
    for user in top_gifters:
        user["badge"] = get_gifter_badge(user.get("total_gifts_given", 0))
    
    return {"leaderboard": top_gifters}

# ============== WALLET & PAYMENTS ==============

COIN_PACKAGES = {
    "starter": {"coins": 100, "price": 0.99},
    "popular": {"coins": 500, "price": 4.99},
    "value": {"coins": 1200, "price": 9.99},
    "premium": {"coins": 3000, "price": 19.99},
    "ultimate": {"coins": 10000, "price": 49.99}
}

@api_router.get("/wallet/packages")
async def get_coin_packages():
    return [{"id": k, **v} for k, v in COIN_PACKAGES.items()]

@api_router.post("/wallet/topup")
async def create_topup_session(data: WalletTopupRequest, user: dict = Depends(get_current_user)):
    if data.package_id not in COIN_PACKAGES:
        raise HTTPException(status_code=400, detail="Invalid package")
    
    package = COIN_PACKAGES[data.package_id]
    
    from emergentintegrations.payments.stripe.checkout import StripeCheckout, CheckoutSessionRequest
    
    webhook_url = f"{data.origin_url}/api/webhook/stripe"
    stripe_checkout = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url=webhook_url)
    
    success_url = f"{data.origin_url}/wallet?session_id={{CHECKOUT_SESSION_ID}}"
    cancel_url = f"{data.origin_url}/wallet"
    
    checkout_request = CheckoutSessionRequest(
        amount=float(package["price"]),
        currency="usd",
        success_url=success_url,
        cancel_url=cancel_url,
        metadata={
            "user_id": user["id"],
            "package_id": data.package_id,
            "coins": str(package["coins"]),
            "type": "wallet_topup"
        }
    )
    
    session = await stripe_checkout.create_checkout_session(checkout_request)
    
    # Record pending transaction
    transaction = {
        "id": str(uuid.uuid4()),
        "session_id": session.session_id,
        "user_id": user["id"],
        "package_id": data.package_id,
        "coins": package["coins"],
        "amount": package["price"],
        "currency": "usd",
        "status": "pending",
        "payment_status": "initiated",
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.payment_transactions.insert_one(transaction)
    
    return {"url": session.url, "session_id": session.session_id}

@api_router.get("/wallet/status/{session_id}")
async def check_payment_status(session_id: str, user: dict = Depends(get_current_user)):
    transaction = await db.payment_transactions.find_one({"session_id": session_id, "user_id": user["id"]}, {"_id": 0})
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaction not found")
    
    if transaction["payment_status"] == "paid":
        return {"status": "paid", "coins_added": transaction["coins"]}
    
    from emergentintegrations.payments.stripe.checkout import StripeCheckout
    
    stripe_checkout = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url="")
    status = await stripe_checkout.get_checkout_status(session_id)
    
    if status.payment_status == "paid" and transaction["payment_status"] != "paid":
        # Credit coins
        await db.users.update_one({"id": user["id"]}, {"$inc": {"wallet_balance": transaction["coins"]}})
        await db.payment_transactions.update_one(
            {"session_id": session_id},
            {"$set": {"status": "completed", "payment_status": "paid"}}
        )
        return {"status": "paid", "coins_added": transaction["coins"]}
    
    return {"status": status.status, "payment_status": status.payment_status}

@api_router.post("/webhook/stripe")
async def stripe_webhook(request: Request):
    body = await request.body()
    signature = request.headers.get("Stripe-Signature")
    
    try:
        from emergentintegrations.payments.stripe.checkout import StripeCheckout
        stripe_checkout = StripeCheckout(api_key=STRIPE_API_KEY, webhook_url="")
        event = await stripe_checkout.handle_webhook(body, signature)
        
        if event.payment_status == "paid":
            transaction = await db.payment_transactions.find_one({"session_id": event.session_id}, {"_id": 0})
            if transaction and transaction["payment_status"] != "paid":
                await db.users.update_one({"id": transaction["user_id"]}, {"$inc": {"wallet_balance": transaction["coins"]}})
                await db.payment_transactions.update_one(
                    {"session_id": event.session_id},
                    {"$set": {"status": "completed", "payment_status": "paid"}}
                )
        
        return {"received": True}
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return {"received": True}

# ============== LEADERBOARD ==============

@api_router.get("/leaderboard")
async def get_leaderboard(category: str = "votes", limit: int = 10):
    if category == "votes":
        users = await db.users.find({}, {"_id": 0, "password_hash": 0}).sort("total_votes_received", -1).limit(limit).to_list(limit)
    elif category == "wins":
        users = await db.users.find({}, {"_id": 0, "password_hash": 0}).sort("total_wins", -1).limit(limit).to_list(limit)
    elif category == "earnings":
        users = await db.users.find({}, {"_id": 0, "password_hash": 0}).sort("wallet_balance", -1).limit(limit).to_list(limit)
    else:
        users = await db.users.find({}, {"_id": 0, "password_hash": 0}).limit(limit).to_list(limit)
    
    return [{"rank": i+1, **u} for i, u in enumerate(users)]

# ============== USER PROFILE ==============

@api_router.get("/users/search")
async def search_users_endpoint(q: str, limit: int = 10, request: Request = None):
    """Search users by username or display name - PUBLIC endpoint"""
    if not q or len(q) < 2:
        return []
    
    # Get current user if authenticated (to exclude self from results)
    current_user = await get_optional_user(request)
    
    query_filter = {
        "$or": [
            {"username": {"$regex": q, "$options": "i"}},
            {"display_name": {"$regex": q, "$options": "i"}}
        ]
    }
    
    # Exclude current user from results if logged in
    if current_user:
        query_filter = {
            "$and": [
                {"id": {"$ne": current_user["id"]}},
                query_filter
            ]
        }
    
    users = await db.users.find(
        query_filter,
        {"_id": 0, "id": 1, "username": 1, "display_name": 1, "avatar_url": 1, "is_contestant": 1}
    ).limit(limit).to_list(limit)
    
    return users

@api_router.get("/users/{user_id}")
async def get_user_profile(user_id: str):
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    competitions = await db.competitions.find({"contestant_id": user_id}, {"_id": 0}).to_list(100)
    
    # Add gifter badge
    gifter_badge = get_gifter_badge(user.get("total_gifts_given", 0))
    
    # Get follow counts (in case they're not cached correctly)
    followers_count = await db.follows.count_documents({"following_id": user_id})
    following_count = await db.follows.count_documents({"follower_id": user_id})
    
    return {
        **user, 
        "competitions": competitions, 
        "gifter_badge": gifter_badge,
        "followers_count": followers_count,
        "following_count": following_count
    }

@api_router.put("/users/me")
async def update_profile(display_name: Optional[str] = None, avatar_url: Optional[str] = None, user: dict = Depends(get_current_user)):
    updates = {}
    if display_name:
        updates["display_name"] = display_name
    if avatar_url:
        updates["avatar_url"] = avatar_url
    
    if updates:
        await db.users.update_one({"id": user["id"]}, {"$set": updates})
    
    updated_user = await db.users.find_one({"id": user["id"]}, {"_id": 0, "password_hash": 0})
    return updated_user

# ============== TOURNAMENT HIGHLIGHTS SYSTEM ==============

async def generate_tournament_highlights(tournament_id: str):
    """Generate highlights when a tournament completes"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament or tournament["status"] != "completed":
        return []
    
    highlights = []
    contestants = tournament.get("contestants", [])
    rounds = tournament.get("rounds", [])
    winners = tournament.get("winners", [])
    
    # 1. Tournament Champion Highlight
    if winners and len(winners) > 0:
        champion = winners[0]
        champion_contestant = next((c for c in contestants if c["user_id"] == champion["user_id"]), {})
        
        highlight = {
            "id": str(uuid.uuid4()),
            "tournament_id": tournament_id,
            "tournament_name": tournament["name"],
            "highlight_type": HighlightType.TOURNAMENT_WINNER,
            "title": f"🏆 {champion['display_name']} Wins {tournament['name']}!",
            "description": f"Congratulations to {champion['display_name']} for winning the championship and taking home ${champion.get('prize_won', 0):.2f}!",
            "featured_contestants": [{
                "user_id": champion["user_id"],
                "display_name": champion["display_name"],
                "avatar_url": champion.get("avatar_url"),
                "video_url": champion_contestant.get("current_video_url"),
                "rank": 1,
                "prize_won": champion.get("prize_won", 0)
            }],
            "stats": {
                "total_votes": champion_contestant.get("votes", 0),
                "total_gifts": champion_contestant.get("gifts", 0),
                "prize_won": champion.get("prize_won", 0),
                "rounds_won": 5
            },
            "thumbnail_url": champion.get("avatar_url"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "views": 0,
            "likes": 0
        }
        highlights.append(highlight)
    
    # 2. Podium Finishers (Top 3)
    if len(winners) >= 3:
        podium_highlight = {
            "id": str(uuid.uuid4()),
            "tournament_id": tournament_id,
            "tournament_name": tournament["name"],
            "highlight_type": "podium_finishers",
            "title": f"🥇🥈🥉 {tournament['name']} Final Standings",
            "description": f"1st: {winners[0]['display_name']} | 2nd: {winners[1]['display_name']} | 3rd: {winners[2]['display_name']}",
            "featured_contestants": [
                {
                    "user_id": w["user_id"],
                    "display_name": w["display_name"],
                    "avatar_url": w.get("avatar_url"),
                    "rank": w.get("rank"),
                    "prize_won": w.get("prize_won", 0)
                } for w in winners[:3]
            ],
            "stats": {
                "total_prize_pool": tournament.get("prize_pool", 0),
                "total_participants": tournament.get("max_participants", 32)
            },
            "created_at": datetime.now(timezone.utc).isoformat(),
            "views": 0,
            "likes": 0
        }
        highlights.append(podium_highlight)
    
    # 3. Find Close Matches (vote difference <= 10%)
    for round_data in rounds:
        for matchup in round_data.get("matchups", []):
            if matchup.get("status") == "completed" and matchup.get("winner_id"):
                votes_a = matchup["contestant_a"].get("votes", 0)
                votes_b = matchup["contestant_b"].get("votes", 0)
                total_votes = votes_a + votes_b
                
                if total_votes > 0:
                    vote_diff = abs(votes_a - votes_b)
                    diff_percentage = (vote_diff / total_votes) * 100
                    
                    if diff_percentage <= 10 and total_votes >= 10:
                        winner = matchup["contestant_a"] if matchup["winner_id"] == matchup["contestant_a"]["user_id"] else matchup["contestant_b"]
                        loser = matchup["contestant_b"] if matchup["winner_id"] == matchup["contestant_a"]["user_id"] else matchup["contestant_a"]
                        
                        highlight = {
                            "id": str(uuid.uuid4()),
                            "tournament_id": tournament_id,
                            "tournament_name": tournament["name"],
                            "highlight_type": HighlightType.CLOSE_MATCH,
                            "title": f"⚔️ Nail-Biter: {winner['display_name']} vs {loser['display_name']}",
                            "description": f"An incredibly close match decided by just {vote_diff} votes ({diff_percentage:.1f}% margin)!",
                            "featured_contestants": [
                                {
                                    "user_id": winner["user_id"],
                                    "display_name": winner["display_name"],
                                    "avatar_url": winner.get("avatar_url"),
                                    "video_url": winner.get("video_url"),
                                    "votes": winner.get("votes", 0),
                                    "result": "winner"
                                },
                                {
                                    "user_id": loser["user_id"],
                                    "display_name": loser["display_name"],
                                    "avatar_url": loser.get("avatar_url"),
                                    "video_url": loser.get("video_url"),
                                    "votes": loser.get("votes", 0),
                                    "result": "loser"
                                }
                            ],
                            "stats": {
                                "vote_difference": vote_diff,
                                "margin_percentage": diff_percentage,
                                "total_votes": total_votes,
                                "round": round_data.get("round_number")
                            },
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "views": 0,
                            "likes": 0
                        }
                        highlights.append(highlight)
    
    # 4. Biggest Vote Margin (Dominant Performance)
    biggest_margin = None
    biggest_margin_matchup = None
    
    for round_data in rounds:
        for matchup in round_data.get("matchups", []):
            if matchup.get("status") == "completed":
                votes_a = matchup["contestant_a"].get("votes", 0)
                votes_b = matchup["contestant_b"].get("votes", 0)
                margin = abs(votes_a - votes_b)
                
                if biggest_margin is None or margin > biggest_margin:
                    biggest_margin = margin
                    biggest_margin_matchup = matchup
    
    if biggest_margin_matchup and biggest_margin > 20:
        winner = biggest_margin_matchup["contestant_a"] if biggest_margin_matchup["winner_id"] == biggest_margin_matchup["contestant_a"]["user_id"] else biggest_margin_matchup["contestant_b"]
        
        highlight = {
            "id": str(uuid.uuid4()),
            "tournament_id": tournament_id,
            "tournament_name": tournament["name"],
            "highlight_type": HighlightType.BIGGEST_VOTE_MARGIN,
            "title": f"💪 Dominant Performance by {winner['display_name']}",
            "description": f"{winner['display_name']} crushed the competition with a {biggest_margin} vote lead!",
            "featured_contestants": [{
                "user_id": winner["user_id"],
                "display_name": winner["display_name"],
                "avatar_url": winner.get("avatar_url"),
                "video_url": winner.get("video_url"),
                "votes": winner.get("votes", 0)
            }],
            "stats": {
                "vote_margin": biggest_margin,
                "winner_votes": winner.get("votes", 0)
            },
            "created_at": datetime.now(timezone.utc).isoformat(),
            "views": 0,
            "likes": 0
        }
        highlights.append(highlight)
    
    # 5. Most Gifted Contestant
    most_gifted = max(contestants, key=lambda c: c.get("gifts", 0), default=None)
    if most_gifted and most_gifted.get("gifts", 0) > 0:
        highlight = {
            "id": str(uuid.uuid4()),
            "tournament_id": tournament_id,
            "tournament_name": tournament["name"],
            "highlight_type": HighlightType.MOST_GIFTED,
            "title": f"🎁 Fan Favorite: {most_gifted['display_name']}",
            "description": f"{most_gifted['display_name']} received the most gifts from fans with {most_gifted.get('gifts', 0)} gifts!",
            "featured_contestants": [{
                "user_id": most_gifted["user_id"],
                "display_name": most_gifted["display_name"],
                "avatar_url": most_gifted.get("avatar_url"),
                "video_url": most_gifted.get("current_video_url"),
                "gifts": most_gifted.get("gifts", 0)
            }],
            "stats": {
                "total_gifts": most_gifted.get("gifts", 0)
            },
            "created_at": datetime.now(timezone.utc).isoformat(),
            "views": 0,
            "likes": 0
        }
        highlights.append(highlight)
    
    # 6. Finals Showdown
    finals_round = next((r for r in rounds if r.get("round_number") == 5), None)
    if finals_round:
        finals_matchup = next((m for m in finals_round.get("matchups", []) if m.get("match_type") == "finals"), None)
        if finals_matchup and finals_matchup.get("status") == "completed":
            highlight = {
                "id": str(uuid.uuid4()),
                "tournament_id": tournament_id,
                "tournament_name": tournament["name"],
                "highlight_type": HighlightType.FINAL_SHOWDOWN,
                "title": f"🔥 Championship Final: {finals_matchup['contestant_a']['display_name']} vs {finals_matchup['contestant_b']['display_name']}",
                "description": f"The epic finale that decided the champion! {finals_matchup['contestant_a'].get('votes', 0)} vs {finals_matchup['contestant_b'].get('votes', 0)} votes.",
                "featured_contestants": [
                    {
                        "user_id": finals_matchup["contestant_a"]["user_id"],
                        "display_name": finals_matchup["contestant_a"]["display_name"],
                        "avatar_url": finals_matchup["contestant_a"].get("avatar_url"),
                        "video_url": finals_matchup["contestant_a"].get("video_url"),
                        "votes": finals_matchup["contestant_a"].get("votes", 0),
                        "is_winner": finals_matchup["winner_id"] == finals_matchup["contestant_a"]["user_id"]
                    },
                    {
                        "user_id": finals_matchup["contestant_b"]["user_id"],
                        "display_name": finals_matchup["contestant_b"]["display_name"],
                        "avatar_url": finals_matchup["contestant_b"].get("avatar_url"),
                        "video_url": finals_matchup["contestant_b"].get("video_url"),
                        "votes": finals_matchup["contestant_b"].get("votes", 0),
                        "is_winner": finals_matchup["winner_id"] == finals_matchup["contestant_b"]["user_id"]
                    }
                ],
                "stats": {
                    "total_votes": finals_matchup["contestant_a"].get("votes", 0) + finals_matchup["contestant_b"].get("votes", 0)
                },
                "created_at": datetime.now(timezone.utc).isoformat(),
                "views": 0,
                "likes": 0
            }
            highlights.append(highlight)
    
    # Save all highlights to database
    if highlights:
        await db.highlights.insert_many(highlights)
        logger.info(f"Generated {len(highlights)} highlights for tournament {tournament_id}")
    
    return highlights

# Highlights API Endpoints

@api_router.get("/highlights")
async def get_highlights(limit: int = 20, skip: int = 0, tournament_id: Optional[str] = None):
    """Get tournament highlights feed"""
    query = {}
    if tournament_id:
        query["tournament_id"] = tournament_id
    
    highlights = await db.highlights.find(
        query, {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    total = await db.highlights.count_documents(query)
    
    return {
        "highlights": highlights,
        "total": total,
        "has_more": skip + limit < total
    }

@api_router.get("/highlights/featured")
async def get_featured_highlights(limit: int = 5):
    """Get featured/trending highlights for homepage"""
    # Get most viewed highlights from the last 7 days
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    
    highlights = await db.highlights.find(
        {"created_at": {"$gte": week_ago}},
        {"_id": 0}
    ).sort([("views", -1), ("likes", -1)]).limit(limit).to_list(limit)
    
    # If not enough recent highlights, get latest ones
    if len(highlights) < limit:
        latest = await db.highlights.find(
            {}, {"_id": 0}
        ).sort("created_at", -1).limit(limit).to_list(limit)
        
        existing_ids = {h["id"] for h in highlights}
        for h in latest:
            if h["id"] not in existing_ids and len(highlights) < limit:
                highlights.append(h)
    
    return {"highlights": highlights}

@api_router.get("/highlights/{highlight_id}")
async def get_highlight(highlight_id: str):
    """Get a specific highlight"""
    highlight = await db.highlights.find_one({"id": highlight_id}, {"_id": 0})
    if not highlight:
        raise HTTPException(status_code=404, detail="Highlight not found")
    
    # Increment view count
    await db.highlights.update_one(
        {"id": highlight_id},
        {"$inc": {"views": 1}}
    )
    
    return highlight

@api_router.post("/highlights/{highlight_id}/like")
async def like_highlight(highlight_id: str, user: dict = Depends(get_current_user)):
    """Like a highlight"""
    highlight = await db.highlights.find_one({"id": highlight_id}, {"_id": 0})
    if not highlight:
        raise HTTPException(status_code=404, detail="Highlight not found")
    
    # Check if user already liked
    existing_like = await db.highlight_likes.find_one({
        "highlight_id": highlight_id,
        "user_id": user["id"]
    })
    
    if existing_like:
        # Unlike
        await db.highlight_likes.delete_one({"id": existing_like["id"]})
        await db.highlights.update_one(
            {"id": highlight_id},
            {"$inc": {"likes": -1}}
        )
        return {"message": "Unliked", "action": "unliked"}
    else:
        # Like
        await db.highlight_likes.insert_one({
            "id": str(uuid.uuid4()),
            "highlight_id": highlight_id,
            "user_id": user["id"],
            "created_at": datetime.now(timezone.utc).isoformat()
        })
        await db.highlights.update_one(
            {"id": highlight_id},
            {"$inc": {"likes": 1}}
        )
        return {"message": "Liked", "action": "liked"}

@api_router.get("/tournaments/{tournament_id}/highlights")
async def get_tournament_highlights(tournament_id: str):
    """Get all highlights for a specific tournament"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0, "name": 1, "status": 1})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    highlights = await db.highlights.find(
        {"tournament_id": tournament_id},
        {"_id": 0}
    ).sort("created_at", -1).to_list(50)
    
    return {
        "tournament_id": tournament_id,
        "tournament_name": tournament.get("name"),
        "highlights": highlights
    }

@api_router.post("/tournaments/{tournament_id}/generate-highlights")
async def trigger_highlight_generation(tournament_id: str, user: dict = Depends(get_current_user)):
    """Manually trigger highlight generation (admin only)"""
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    if tournament["status"] != "completed":
        raise HTTPException(status_code=400, detail="Tournament must be completed to generate highlights")
    
    # Check if highlights already exist
    existing = await db.highlights.count_documents({"tournament_id": tournament_id})
    if existing > 0:
        # Delete existing and regenerate
        await db.highlights.delete_many({"tournament_id": tournament_id})
    
    highlights = await generate_tournament_highlights(tournament_id)
    
    return {
        "message": f"Generated {len(highlights)} highlights",
        "highlights": highlights
    }

# ============== FOLLOW SYSTEM ==============

@api_router.post("/users/{user_id}/follow")
async def follow_user(user_id: str, current_user: dict = Depends(get_current_user)):
    """Follow a user"""
    if user_id == current_user["id"]:
        raise HTTPException(status_code=400, detail="You cannot follow yourself")
    
    target_user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Check if already following
    existing = await db.follows.find_one({
        "follower_id": current_user["id"],
        "following_id": user_id
    })
    if existing:
        raise HTTPException(status_code=400, detail="Already following this user")
    
    # Create follow record
    follow_record = {
        "id": str(uuid.uuid4()),
        "follower_id": current_user["id"],
        "following_id": user_id,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.follows.insert_one(follow_record)
    
    # Update follower counts
    await db.users.update_one({"id": current_user["id"]}, {"$inc": {"following_count": 1}})
    await db.users.update_one({"id": user_id}, {"$inc": {"followers_count": 1}})
    
    return {"message": f"You are now following {target_user['display_name']}", "following": True}

@api_router.delete("/users/{user_id}/follow")
async def unfollow_user(user_id: str, current_user: dict = Depends(get_current_user)):
    """Unfollow a user"""
    if user_id == current_user["id"]:
        raise HTTPException(status_code=400, detail="You cannot unfollow yourself")
    
    # Check if following
    existing = await db.follows.find_one({
        "follower_id": current_user["id"],
        "following_id": user_id
    })
    if not existing:
        raise HTTPException(status_code=400, detail="You are not following this user")
    
    # Remove follow record
    await db.follows.delete_one({
        "follower_id": current_user["id"],
        "following_id": user_id
    })
    
    # Update follower counts
    await db.users.update_one({"id": current_user["id"]}, {"$inc": {"following_count": -1}})
    await db.users.update_one({"id": user_id}, {"$inc": {"followers_count": -1}})
    
    return {"message": "Unfollowed successfully", "following": False}

@api_router.get("/users/{user_id}/follow-status")
async def check_follow_status(user_id: str, current_user: dict = Depends(get_current_user)):
    """Check if current user is following target user"""
    existing = await db.follows.find_one({
        "follower_id": current_user["id"],
        "following_id": user_id
    })
    return {"is_following": existing is not None}

@api_router.get("/users/{user_id}/followers")
async def get_followers(user_id: str, limit: int = 20, skip: int = 0):
    """Get list of followers for a user"""
    follows = await db.follows.find(
        {"following_id": user_id},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Get user details for each follower
    follower_ids = [f["follower_id"] for f in follows]
    users = await db.users.find(
        {"id": {"$in": follower_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1, "followers_count": 1}
    ).to_list(limit)
    
    user_map = {u["id"]: u for u in users}
    followers = []
    for f in follows:
        user_data = user_map.get(f["follower_id"], {})
        followers.append({
            **user_data,
            "followed_at": f["created_at"]
        })
    
    total = await db.follows.count_documents({"following_id": user_id})
    
    return {"followers": followers, "total": total}

@api_router.get("/users/{user_id}/following")
async def get_following(user_id: str, limit: int = 20, skip: int = 0):
    """Get list of users that a user is following"""
    follows = await db.follows.find(
        {"follower_id": user_id},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Get user details for each followed user
    following_ids = [f["following_id"] for f in follows]
    users = await db.users.find(
        {"id": {"$in": following_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1, "followers_count": 1}
    ).to_list(limit)
    
    user_map = {u["id"]: u for u in users}
    following = []
    for f in follows:
        user_data = user_map.get(f["following_id"], {})
        following.append({
            **user_data,
            "followed_at": f["created_at"]
        })
    
    total = await db.follows.count_documents({"follower_id": user_id})
    
    return {"following": following, "total": total}

# ============== REFERRAL SYSTEM ==============

@api_router.get("/referrals/my-code")
async def get_my_referral_code(user: dict = Depends(get_current_user)):
    """Get user's referral code and stats"""
    # Generate code if user doesn't have one
    if not user.get("referral_code"):
        referral_code = generate_referral_code(user["username"])
        await db.users.update_one(
            {"id": user["id"]},
            {"$set": {"referral_code": referral_code, "referral_count": 0, "referral_earnings": 0.0}}
        )
    else:
        referral_code = user["referral_code"]
    
    # Get referral stats
    referrals = await db.referrals.find(
        {"referrer_id": user["id"]},
        {"_id": 0}
    ).to_list(100)
    
    stats = {
        "total_referrals": len(referrals),
        "pending": len([r for r in referrals if r["status"] == "registered"]),
        "active": len([r for r in referrals if r["status"] == "tournament_joined"]),
        "earned": user.get("referral_earnings", 0.0)
    }
    
    return {
        "referral_code": referral_code,
        "referral_link": f"?ref={referral_code}",
        "stats": stats,
        "bonus_per_referral": REFERRAL_BONUS
    }

@api_router.get("/referrals/list")
async def get_my_referrals(user: dict = Depends(get_current_user), limit: int = 20, skip: int = 0):
    """Get list of users referred by current user"""
    referrals = await db.referrals.find(
        {"referrer_id": user["id"]},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Get user details for each referee
    referee_ids = [r["referee_id"] for r in referrals]
    users = await db.users.find(
        {"id": {"$in": referee_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1, "is_contestant": 1}
    ).to_list(limit)
    
    user_map = {u["id"]: u for u in users}
    
    referral_list = []
    for r in referrals:
        user_data = user_map.get(r["referee_id"], {})
        referral_list.append({
            "user": user_data,
            "status": r["status"],
            "bonus_paid": r.get("bonus_paid", False),
            "referred_at": r["created_at"]
        })
    
    total = await db.referrals.count_documents({"referrer_id": user["id"]})
    
    return {"referrals": referral_list, "total": total}

@api_router.get("/referrals/validate/{code}")
async def validate_referral_code(code: str):
    """Check if a referral code is valid"""
    referrer = await db.users.find_one(
        {"referral_code": code.upper()},
        {"_id": 0, "id": 1, "display_name": 1, "username": 1, "avatar_url": 1}
    )
    if not referrer:
        raise HTTPException(status_code=404, detail="Invalid referral code")
    
    return {
        "valid": True,
        "referrer": referrer
    }

# ============== PAYMENT METHODS ==============

@api_router.put("/users/me/payment-methods")
async def update_payment_methods(data: PaymentMethodUpdate, user: dict = Depends(get_current_user)):
    updates = {"payment_methods": {}}
    
    if data.paypal_email:
        updates["payment_methods"]["paypal"] = {"email": data.paypal_email}
    
    if data.bank_account_number:
        updates["payment_methods"]["bank"] = {
            "account_name": data.bank_account_name,
            "account_number": data.bank_account_number,
            "routing_number": data.bank_routing_number,
            "bank_name": data.bank_name
        }
    
    await db.users.update_one({"id": user["id"]}, {"$set": updates})
    updated_user = await db.users.find_one({"id": user["id"]}, {"_id": 0, "password_hash": 0})
    return updated_user

@api_router.get("/users/me/payment-methods")
async def get_payment_methods(user: dict = Depends(get_current_user)):
    return user.get("payment_methods", {})

# ============== WITHDRAWALS ==============

MIN_WITHDRAWAL_AMOUNT = 10.0  # Minimum $10 to withdraw

@api_router.get("/withdrawals")
async def get_withdrawals(user: dict = Depends(get_current_user)):
    withdrawals = await db.withdrawals.find({"user_id": user["id"]}, {"_id": 0}).sort("created_at", -1).to_list(100)
    return withdrawals

@api_router.post("/withdrawals", response_model=WithdrawalResponse)
async def create_withdrawal(data: WithdrawalRequest, user: dict = Depends(get_current_user)):
    # Validate amount
    if data.amount < MIN_WITHDRAWAL_AMOUNT:
        raise HTTPException(status_code=400, detail=f"Minimum withdrawal amount is ${MIN_WITHDRAWAL_AMOUNT}")
    
    if user.get("wallet_balance", 0) < data.amount:
        raise HTTPException(status_code=400, detail="Insufficient balance")
    
    # Validate method and required fields
    if data.method == "paypal":
        if not data.paypal_email:
            # Check if user has saved PayPal
            saved_methods = user.get("payment_methods", {})
            if not saved_methods.get("paypal", {}).get("email"):
                raise HTTPException(status_code=400, detail="PayPal email is required")
            withdrawal_paypal_email = saved_methods["paypal"]["email"]
        else:
            withdrawal_paypal_email = data.paypal_email
        # Store for later use in withdrawal record
        _ = withdrawal_paypal_email
    elif data.method == "bank":
        saved_methods = user.get("payment_methods", {})
        if not data.bank_account_number and not saved_methods.get("bank", {}).get("account_number"):
            raise HTTPException(status_code=400, detail="Bank account details are required")
    else:
        raise HTTPException(status_code=400, detail="Invalid withdrawal method. Use 'paypal' or 'bank'")
    
    # Check for pending withdrawals
    pending = await db.withdrawals.find_one({"user_id": user["id"], "status": "pending"})
    if pending:
        raise HTTPException(status_code=400, detail="You have a pending withdrawal. Please wait for it to be processed.")
    
    # Create withdrawal request
    withdrawal_id = str(uuid.uuid4())
    withdrawal = {
        "id": withdrawal_id,
        "user_id": user["id"],
        "amount": data.amount,
        "method": data.method,
        "paypal_email": data.paypal_email if data.method == "paypal" else None,
        "bank_details": {
            "account_name": data.bank_account_name,
            "account_number": data.bank_account_number,
            "routing_number": data.bank_routing_number,
            "bank_name": data.bank_name
        } if data.method == "bank" else None,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "processed_at": None
    }
    
    # Deduct from wallet
    await db.users.update_one({"id": user["id"]}, {"$inc": {"wallet_balance": -data.amount}})
    await db.withdrawals.insert_one(withdrawal)
    
    return WithdrawalResponse(
        id=withdrawal_id,
        user_id=user["id"],
        amount=data.amount,
        method=data.method,
        status="pending",
        created_at=withdrawal["created_at"],
        processed_at=None
    )

@api_router.delete("/withdrawals/{withdrawal_id}")
async def cancel_withdrawal(withdrawal_id: str, user: dict = Depends(get_current_user)):
    withdrawal = await db.withdrawals.find_one({"id": withdrawal_id, "user_id": user["id"]}, {"_id": 0})
    if not withdrawal:
        raise HTTPException(status_code=404, detail="Withdrawal not found")
    
    if withdrawal["status"] != "pending":
        raise HTTPException(status_code=400, detail="Can only cancel pending withdrawals")
    
    # Refund to wallet
    await db.users.update_one({"id": user["id"]}, {"$inc": {"wallet_balance": withdrawal["amount"]}})
    await db.withdrawals.update_one({"id": withdrawal_id}, {"$set": {"status": "cancelled"}})
    
    return {"message": "Withdrawal cancelled and funds returned to wallet"}

# ============== TRIVIA GAME SYSTEM ==============

async def generate_trivia_questions(tier: str, num_questions: int = 20) -> List[dict]:
    """Generate trivia questions using LLM based on tier difficulty"""
    if not EMERGENT_LLM_KEY:
        raise HTTPException(status_code=500, detail="LLM key not configured")
    
    # Get difficulty distribution based on tier
    difficulty_dist = TRIVIA_DIFFICULTY_BY_TIER.get(tier, TRIVIA_DIFFICULTY_BY_TIER["standard"])
    
    questions = []
    question_id_counter = 0
    
    for difficulty, count in difficulty_dist.items():
        if count == 0:
            continue
            
        # Select random topics for variety
        topics_for_batch = random.sample(TRIVIA_TOPICS * 2, min(count, len(TRIVIA_TOPICS) * 2))
        
        try:
            chat = LlmChat(
                api_key=EMERGENT_LLM_KEY,
                session_id=f"trivia-{uuid.uuid4()}",
                system_message="""You are a trivia question generator. Generate high-quality multiple choice questions.
                
IMPORTANT: You MUST respond with ONLY valid JSON, no other text. The JSON must be an array of question objects.

Each question object must have exactly these fields:
- "question": the question text
- "options": array of exactly 4 answer choices
- "correct_answer": index (0-3) of the correct option
- "topic": one of "history", "geography", "biology", "science", "current_events"

Example format:
[{"question": "What is the capital of France?", "options": ["London", "Paris", "Berlin", "Madrid"], "correct_answer": 1, "topic": "geography"}]"""
            ).with_model("openai", "gpt-4o-mini")
            
            difficulty_desc = {
                "easy": "straightforward questions that most people would know",
                "medium": "moderately challenging questions requiring some knowledge",
                "hard": "difficult questions that only knowledgeable people would answer correctly"
            }
            
            prompt = f"""Generate exactly {count} {difficulty} trivia questions ({difficulty_desc[difficulty]}).

Topics to cover: {', '.join(set(topics_for_batch[:count]))}

Requirements:
- Questions should be factually accurate
- Each question must have exactly 4 options
- Only ONE option should be correct
- Options should be plausible (no obviously wrong answers)
- For {difficulty} difficulty: {difficulty_desc[difficulty]}

Return ONLY a JSON array with {count} question objects, nothing else."""

            user_message = UserMessage(text=prompt)
            response = await chat.send_message(user_message)
            
            # Parse the JSON response
            try:
                # Clean up response - remove markdown code blocks if present
                response_text = response.strip()
                if response_text.startswith("```"):
                    response_text = response_text.split("```")[1]
                    if response_text.startswith("json"):
                        response_text = response_text[4:]
                response_text = response_text.strip()
                
                generated_questions = json.loads(response_text)
                
                for q in generated_questions:
                    question_id_counter += 1
                    questions.append({
                        "id": f"q_{question_id_counter}",
                        "question": q["question"],
                        "options": q["options"][:4],  # Ensure only 4 options
                        "correct_answer": int(q["correct_answer"]),
                        "difficulty": difficulty,
                        "topic": q.get("topic", random.choice(TRIVIA_TOPICS)),
                        "time_limit": 5
                    })
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse trivia questions JSON: {e}")
                logger.error(f"Response was: {response[:500]}")
                continue
                
        except Exception as e:
            logger.error(f"Failed to generate trivia questions: {e}")
            continue
    
    # Shuffle questions so difficulty is mixed (but generally progresses)
    # Sort by difficulty order: easy first, then medium, then hard
    difficulty_order = {"easy": 0, "medium": 1, "hard": 2}
    questions.sort(key=lambda x: difficulty_order.get(x["difficulty"], 1))
    
    # Add some randomization within difficulty groups
    easy = [q for q in questions if q["difficulty"] == "easy"]
    medium = [q for q in questions if q["difficulty"] == "medium"]
    hard = [q for q in questions if q["difficulty"] == "hard"]
    
    random.shuffle(easy)
    random.shuffle(medium)
    random.shuffle(hard)
    
    # Interleave to make progression gradual
    final_questions = []
    
    # First third: mostly easy with some medium
    final_questions.extend(easy[:len(easy)//2])
    final_questions.extend(medium[:len(medium)//3])
    random.shuffle(final_questions)
    
    # Second third: mix of easy, medium, hard
    middle = easy[len(easy)//2:] + medium[len(medium)//3:2*len(medium)//3] + hard[:len(hard)//3]
    random.shuffle(middle)
    final_questions.extend(middle)
    
    # Final third: mostly medium and hard
    end = medium[2*len(medium)//3:] + hard[len(hard)//3:]
    random.shuffle(end)
    final_questions.extend(end)
    
    return final_questions[:num_questions]

@api_router.post("/trivia/start")
async def start_trivia_game(
    tournament_id: str,
    matchup_id: Optional[str] = None,
    user: dict = Depends(get_current_user)
):
    """Start a new trivia game session for a tournament"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")
    
    # Verify this is a trivia tournament
    category = await db.categories.find_one({"id": tournament.get("category_id")}, {"_id": 0})
    if not category or category.get("slug") != "trivia":
        raise HTTPException(status_code=400, detail="This tournament is not a trivia competition")
    
    # Check if user is a contestant
    contestant = next((c for c in tournament.get("contestants", []) if c["user_id"] == user["id"]), None)
    if not contestant:
        raise HTTPException(status_code=403, detail="You are not a contestant in this tournament")
    
    # Check for existing incomplete session
    existing_session = await db.trivia_sessions.find_one({
        "user_id": user["id"],
        "tournament_id": tournament_id,
        "status": "in_progress"
    }, {"_id": 0})
    
    if existing_session:
        return existing_session
    
    # Determine tier from tournament
    tier = tournament.get("tier", "standard").lower()
    
    # Generate questions
    try:
        questions = await generate_trivia_questions(tier, 20)
    except Exception as e:
        logger.error(f"Failed to generate questions: {e}")
        raise HTTPException(status_code=500, detail="Failed to generate trivia questions")
    
    if len(questions) < 20:
        logger.warning(f"Only generated {len(questions)} questions, padding with fallback")
        # Add fallback questions if needed
        while len(questions) < 20:
            questions.append({
                "id": f"q_fallback_{len(questions)}",
                "question": "What is 2 + 2?",
                "options": ["3", "4", "5", "6"],
                "correct_answer": 1,
                "difficulty": "easy",
                "topic": "science",
                "time_limit": 5
            })
    
    # Create session
    session_id = str(uuid.uuid4())
    session = {
        "id": session_id,
        "user_id": user["id"],
        "tournament_id": tournament_id,
        "matchup_id": matchup_id,
        "tier": tier,
        "questions": questions,
        "current_question": 0,
        "answers": [],
        "score": 0.0,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "completed_at": None,
        "status": "in_progress"
    }
    
    await db.trivia_sessions.insert_one(session)
    
    # Return session without correct answers
    safe_questions = []
    for q in questions:
        safe_questions.append({
            "id": q["id"],
            "question": q["question"],
            "options": q["options"],
            "difficulty": q["difficulty"],
            "topic": q["topic"],
            "time_limit": q["time_limit"]
        })
    
    return {
        "session_id": session_id,
        "total_questions": len(questions),
        "current_question": 0,
        "first_question": safe_questions[0] if safe_questions else None,
        "tier": tier,
        "started_at": session["started_at"]
    }

@api_router.get("/trivia/session/{session_id}")
async def get_trivia_session(session_id: str, user: dict = Depends(get_current_user)):
    """Get current trivia session state"""
    session = await db.trivia_sessions.find_one({"id": session_id}, {"_id": 0})
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    if session["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Not your session")
    
    # Return session without correct answers for unanswered questions
    current_idx = session["current_question"]
    questions = session["questions"]
    
    # Get current question (without answer)
    current_question = None
    if current_idx < len(questions):
        q = questions[current_idx]
        current_question = {
            "id": q["id"],
            "question": q["question"],
            "options": q["options"],
            "difficulty": q["difficulty"],
            "topic": q["topic"],
            "time_limit": q["time_limit"],
            "question_number": current_idx + 1
        }
    
    return {
        "session_id": session_id,
        "status": session["status"],
        "current_question": current_idx,
        "total_questions": len(questions),
        "score": session["score"],
        "answers_count": len(session["answers"]),
        "question": current_question,
        "started_at": session["started_at"],
        "completed_at": session.get("completed_at")
    }

@api_router.post("/trivia/session/{session_id}/answer")
async def submit_trivia_answer(
    session_id: str,
    answer_data: TriviaAnswerSubmit,
    user: dict = Depends(get_current_user)
):
    """Submit an answer for the current trivia question"""
    session = await db.trivia_sessions.find_one({"id": session_id}, {"_id": 0})
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    if session["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Not your session")
    
    if session["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="Game already completed")
    
    current_idx = session["current_question"]
    questions = session["questions"]
    
    if current_idx >= len(questions):
        raise HTTPException(status_code=400, detail="No more questions")
    
    current_question = questions[current_idx]
    
    # Verify question ID matches
    if answer_data.question_id != current_question["id"]:
        raise HTTPException(status_code=400, detail="Question ID mismatch")
    
    # Check if answer is correct
    is_correct = answer_data.answer == current_question["correct_answer"]
    time_taken = min(answer_data.time_taken, 5.0)  # Cap at 5 seconds
    
    # Calculate points
    points = 0.0
    speed_bonus = 0.0
    
    if is_correct:
        points = 1.0
        # Speed bonus: 0.5 points if answered in less than 2.5 seconds
        if time_taken <= 2.5:
            speed_bonus = 0.5
    
    total_points = points + speed_bonus
    
    # Record answer
    answer_record = {
        "question_id": answer_data.question_id,
        "answer": answer_data.answer,
        "correct_answer": current_question["correct_answer"],
        "is_correct": is_correct,
        "time_taken": time_taken,
        "points": points,
        "speed_bonus": speed_bonus,
        "total_points": total_points
    }
    
    # Update session
    new_score = session["score"] + total_points
    new_question_idx = current_idx + 1
    new_status = "completed" if new_question_idx >= len(questions) else "in_progress"
    
    update_data = {
        "$push": {"answers": answer_record},
        "$set": {
            "current_question": new_question_idx,
            "score": new_score,
            "status": new_status
        }
    }
    
    if new_status == "completed":
        update_data["$set"]["completed_at"] = datetime.now(timezone.utc).isoformat()
    
    await db.trivia_sessions.update_one({"id": session_id}, update_data)
    
    # Get next question if available
    next_question = None
    if new_question_idx < len(questions):
        nq = questions[new_question_idx]
        next_question = {
            "id": nq["id"],
            "question": nq["question"],
            "options": nq["options"],
            "difficulty": nq["difficulty"],
            "topic": nq["topic"],
            "time_limit": nq["time_limit"],
            "question_number": new_question_idx + 1
        }
    
    return {
        "is_correct": is_correct,
        "correct_answer": current_question["correct_answer"],
        "points_earned": total_points,
        "speed_bonus": speed_bonus,
        "current_score": new_score,
        "questions_answered": new_question_idx,
        "total_questions": len(questions),
        "game_completed": new_status == "completed",
        "next_question": next_question
    }

@api_router.get("/trivia/session/{session_id}/results")
async def get_trivia_results(session_id: str, user: dict = Depends(get_current_user)):
    """Get final results for a completed trivia session"""
    session = await db.trivia_sessions.find_one({"id": session_id}, {"_id": 0})
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    if session["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="Not your session")
    
    if session["status"] != "completed":
        raise HTTPException(status_code=400, detail="Game not completed yet")
    
    # Calculate stats
    answers = session["answers"]
    correct_count = sum(1 for a in answers if a["is_correct"])
    total_speed_bonus = sum(a.get("speed_bonus", 0) for a in answers)
    avg_time = sum(a["time_taken"] for a in answers) / len(answers) if answers else 0
    
    # Get breakdown by difficulty
    difficulty_stats = {"easy": {"correct": 0, "total": 0}, "medium": {"correct": 0, "total": 0}, "hard": {"correct": 0, "total": 0}}
    for i, answer in enumerate(answers):
        if i < len(session["questions"]):
            diff = session["questions"][i]["difficulty"]
            difficulty_stats[diff]["total"] += 1
            if answer["is_correct"]:
                difficulty_stats[diff]["correct"] += 1
    
    # Get breakdown by topic
    topic_stats = {}
    for i, answer in enumerate(answers):
        if i < len(session["questions"]):
            topic = session["questions"][i]["topic"]
            if topic not in topic_stats:
                topic_stats[topic] = {"correct": 0, "total": 0}
            topic_stats[topic]["total"] += 1
            if answer["is_correct"]:
                topic_stats[topic]["correct"] += 1
    
    return {
        "session_id": session_id,
        "final_score": session["score"],
        "max_possible_score": len(answers) * 1.5,  # 1 point + 0.5 speed bonus each
        "correct_answers": correct_count,
        "total_questions": len(answers),
        "accuracy_percentage": (correct_count / len(answers) * 100) if answers else 0,
        "speed_bonuses_earned": total_speed_bonus,
        "average_answer_time": round(avg_time, 2),
        "tier": session.get("tier", "standard"),
        "difficulty_breakdown": difficulty_stats,
        "topic_breakdown": topic_stats,
        "started_at": session["started_at"],
        "completed_at": session.get("completed_at"),
        "tournament_id": session["tournament_id"]
    }

@api_router.get("/trivia/leaderboard/{tournament_id}")
async def get_trivia_leaderboard(tournament_id: str):
    """Get trivia leaderboard for a tournament"""
    sessions = await db.trivia_sessions.find(
        {"tournament_id": tournament_id, "status": "completed"},
        {"_id": 0}
    ).sort("score", -1).to_list(100)
    
    # Get user info for each session
    leaderboard = []
    for session in sessions:
        user = await db.users.find_one({"id": session["user_id"]}, {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1})
        if user:
            leaderboard.append({
                "user_id": user["id"],
                "display_name": user.get("display_name", "Unknown"),
                "avatar_url": user.get("avatar_url"),
                "score": session["score"],
                "correct_answers": sum(1 for a in session["answers"] if a["is_correct"]),
                "total_questions": len(session["answers"]),
                "completed_at": session.get("completed_at")
            })
    
    return {"leaderboard": leaderboard}

# ============== USER POSTS (PROFILE GALLERY) ==============

# Create directories for user posts
(UPLOAD_DIR / "posts").mkdir(exist_ok=True)

@api_router.post("/users/posts", response_model=UserPostResponse)
async def create_user_post(
    file: UploadFile = File(...),
    caption: Optional[str] = Form(None),
    user: dict = Depends(get_current_user)
):
    """Upload a picture or video to user's profile gallery"""
    # Determine media type
    content_type = file.content_type or ""
    if content_type.startswith("image/"):
        media_type = "image"
        allowed_types = ["image/jpeg", "image/png", "image/gif", "image/webp"]
        max_size = 10 * 1024 * 1024  # 10MB for images
    elif content_type.startswith("video/"):
        media_type = "video"
        allowed_types = ["video/mp4", "video/webm", "video/quicktime"]
        max_size = 100 * 1024 * 1024  # 100MB for videos
    else:
        raise HTTPException(status_code=400, detail="Invalid file type. Only images and videos allowed.")
    
    if content_type not in allowed_types:
        raise HTTPException(status_code=400, detail=f"File type {content_type} not allowed")
    
    # Read file and check size
    content = await file.read()
    if len(content) > max_size:
        raise HTTPException(status_code=400, detail=f"File too large. Max size: {max_size // (1024*1024)}MB")
    
    # Generate unique filename
    ext = file.filename.split(".")[-1] if file.filename else ("jpg" if media_type == "image" else "mp4")
    filename = f"{uuid.uuid4()}.{ext}"
    filepath = UPLOAD_DIR / "posts" / filename
    
    # Save file
    async with aiofiles.open(filepath, "wb") as f:
        await f.write(content)
    
    # Create post document
    post_id = str(uuid.uuid4())
    media_url = f"/api/uploads/posts/{filename}"
    
    post_doc = {
        "id": post_id,
        "user_id": user["id"],
        "media_url": media_url,
        "media_type": media_type,
        "thumbnail_url": None,  # Could generate thumbnail for videos
        "caption": caption,
        "likes_count": 0,
        "comments_count": 0,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    
    await db.user_posts.insert_one(post_doc)
    
    return UserPostResponse(
        id=post_id,
        user_id=user["id"],
        user_display_name=user.get("display_name", user["username"]),
        user_avatar=user.get("avatar_url"),
        media_url=media_url,
        media_type=media_type,
        caption=caption,
        likes_count=0,
        comments_count=0,
        created_at=post_doc["created_at"]
    )

@api_router.get("/users/{user_id}/posts")
async def get_user_posts(user_id: str, skip: int = 0, limit: int = 20):
    """Get posts from a user's gallery"""
    user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    
    posts = await db.user_posts.find(
        {"user_id": user_id},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Add user info to each post
    result = []
    for post in posts:
        result.append({
            **post,
            "user_display_name": user.get("display_name", user["username"]),
            "user_avatar": user.get("avatar_url")
        })
    
    return {"posts": result}

@api_router.get("/posts/{post_id}")
async def get_post(post_id: str):
    """Get a specific post"""
    post = await db.user_posts.find_one({"id": post_id}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    
    user = await db.users.find_one({"id": post["user_id"]}, {"_id": 0})
    
    return {
        **post,
        "user_display_name": user.get("display_name", user["username"]) if user else "Unknown",
        "user_avatar": user.get("avatar_url") if user else None
    }

@api_router.delete("/posts/{post_id}")
async def delete_post(post_id: str, user: dict = Depends(get_current_user)):
    """Delete a post"""
    post = await db.user_posts.find_one({"id": post_id}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    
    if post["user_id"] != user["id"] and not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Not authorized to delete this post")
    
    # Delete the file
    filename = post["media_url"].split("/")[-1]
    filepath = UPLOAD_DIR / "posts" / filename
    if filepath.exists():
        filepath.unlink()
    
    # Delete post and related data
    await db.user_posts.delete_one({"id": post_id})
    await db.post_likes.delete_many({"post_id": post_id})
    await db.post_comments.delete_many({"post_id": post_id})
    
    return {"message": "Post deleted"}

@api_router.post("/posts/{post_id}/like")
async def like_post(post_id: str, user: dict = Depends(get_current_user)):
    """Like/unlike a post"""
    post = await db.user_posts.find_one({"id": post_id}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    
    existing_like = await db.post_likes.find_one({
        "post_id": post_id,
        "user_id": user["id"]
    })
    
    if existing_like:
        # Unlike
        await db.post_likes.delete_one({"post_id": post_id, "user_id": user["id"]})
        await db.user_posts.update_one({"id": post_id}, {"$inc": {"likes_count": -1}})
        return {"liked": False, "likes_count": post["likes_count"] - 1}
    else:
        # Like
        await db.post_likes.insert_one({
            "id": str(uuid.uuid4()),
            "post_id": post_id,
            "user_id": user["id"],
            "created_at": datetime.now(timezone.utc).isoformat()
        })
        await db.user_posts.update_one({"id": post_id}, {"$inc": {"likes_count": 1}})
        return {"liked": True, "likes_count": post["likes_count"] + 1}

@api_router.get("/posts/{post_id}/likes")
async def get_post_likes(post_id: str, skip: int = 0, limit: int = 50):
    """Get users who liked a post"""
    likes = await db.post_likes.find(
        {"post_id": post_id},
        {"_id": 0}
    ).skip(skip).limit(limit).to_list(limit)
    
    user_ids = [like["user_id"] for like in likes]
    users = await db.users.find(
        {"id": {"$in": user_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "username": 1}
    ).to_list(len(user_ids))
    
    return {"likes": users}

@api_router.post("/posts/{post_id}/comments", response_model=PostCommentResponse)
async def add_post_comment(post_id: str, data: PostCommentCreate, user: dict = Depends(get_current_user)):
    """Add a comment to a post"""
    post = await db.user_posts.find_one({"id": post_id}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    
    comment_id = str(uuid.uuid4())
    comment_doc = {
        "id": comment_id,
        "post_id": post_id,
        "user_id": user["id"],
        "text": data.text,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    
    await db.post_comments.insert_one(comment_doc)
    await db.user_posts.update_one({"id": post_id}, {"$inc": {"comments_count": 1}})
    
    return PostCommentResponse(
        id=comment_id,
        post_id=post_id,
        user_id=user["id"],
        user_display_name=user.get("display_name", user["username"]),
        user_avatar=user.get("avatar_url"),
        text=data.text,
        created_at=comment_doc["created_at"]
    )

@api_router.get("/posts/{post_id}/comments")
async def get_post_comments(post_id: str, skip: int = 0, limit: int = 50):
    """Get comments for a post"""
    comments = await db.post_comments.find(
        {"post_id": post_id},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Get user info for each comment
    user_ids = list(set([c["user_id"] for c in comments]))
    users = await db.users.find(
        {"id": {"$in": user_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "username": 1}
    ).to_list(len(user_ids))
    user_map = {u["id"]: u for u in users}
    
    result = []
    for comment in comments:
        u = user_map.get(comment["user_id"], {})
        result.append({
            **comment,
            "user_display_name": u.get("display_name", u.get("username", "Unknown")),
            "user_avatar": u.get("avatar_url")
        })
    
    return {"comments": result}

@api_router.delete("/posts/comments/{comment_id}")
async def delete_post_comment(comment_id: str, user: dict = Depends(get_current_user)):
    """Delete a comment"""
    comment = await db.post_comments.find_one({"id": comment_id}, {"_id": 0})
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    
    if comment["user_id"] != user["id"] and not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Not authorized")
    
    await db.post_comments.delete_one({"id": comment_id})
    await db.user_posts.update_one({"id": comment["post_id"]}, {"$inc": {"comments_count": -1}})
    
    return {"message": "Comment deleted"}

@api_router.get("/uploads/posts/{filename}")
async def serve_post_media(filename: str):
    """Serve uploaded post media"""
    filepath = UPLOAD_DIR / "posts" / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="File not found")
    
    # Determine content type
    ext = filename.split(".")[-1].lower()
    content_types = {
        "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "gif": "image/gif", "webp": "image/webp",
        "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime"
    }
    media_type = content_types.get(ext, "application/octet-stream")
    
    return FileResponse(filepath, media_type=media_type)

@api_router.get("/posts/{post_id}/like-status")
async def check_post_like_status(post_id: str, user: dict = Depends(get_current_user)):
    """Check if current user liked a post"""
    existing_like = await db.post_likes.find_one({
        "post_id": post_id,
        "user_id": user["id"]
    })
    return {"liked": existing_like is not None}

# ============== MESSAGING SYSTEM ==============

@api_router.post("/conversations", response_model=ConversationResponse)
async def create_conversation(data: ConversationCreate, user: dict = Depends(get_current_user)):
    """Create a new conversation (DM or group chat)"""
    # Validate participants
    participant_ids = list(set(data.participant_ids + [user["id"]]))  # Include current user
    
    if len(participant_ids) < 2:
        raise HTTPException(status_code=400, detail="A conversation needs at least 2 participants")
    
    is_group = data.is_group or len(participant_ids) > 2
    
    if is_group and not data.name:
        raise HTTPException(status_code=400, detail="Group chats require a name")
    
    # For DMs (non-group), check if conversation already exists
    if not is_group and len(participant_ids) == 2:
        existing = await db.conversations.find_one({
            "is_group": False,
            "participant_ids": {"$all": participant_ids, "$size": 2}
        }, {"_id": 0})
        
        if existing:
            # Return existing conversation
            participants = await get_conversation_participants(existing["participant_ids"])
            return ConversationResponse(
                id=existing["id"],
                participants=participants,
                name=existing.get("name"),
                is_group=existing.get("is_group", False),
                last_message=existing.get("last_message"),
                unread_count=0,
                created_at=existing["created_at"],
                updated_at=existing.get("updated_at", existing["created_at"])
            )
    
    # Verify all participants exist
    users = await db.users.find(
        {"id": {"$in": participant_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "username": 1}
    ).to_list(len(participant_ids))
    
    if len(users) != len(participant_ids):
        raise HTTPException(status_code=400, detail="One or more participants not found")
    
    # Create conversation
    conv_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    
    conv_doc = {
        "id": conv_id,
        "participant_ids": participant_ids,
        "name": data.name if is_group else None,
        "is_group": is_group,
        "created_by": user["id"],
        "last_message": None,
        "created_at": now,
        "updated_at": now
    }
    
    await db.conversations.insert_one(conv_doc)
    
    # Initialize unread counts
    for pid in participant_ids:
        await db.conversation_reads.insert_one({
            "conversation_id": conv_id,
            "user_id": pid,
            "last_read_at": now if pid == user["id"] else None
        })
    
    participants = [{"id": u["id"], "display_name": u.get("display_name", u["username"]), "avatar_url": u.get("avatar_url")} for u in users]
    
    return ConversationResponse(
        id=conv_id,
        participants=participants,
        name=conv_doc["name"],
        is_group=is_group,
        last_message=None,
        unread_count=0,
        created_at=now,
        updated_at=now
    )

async def get_conversation_participants(participant_ids: List[str]) -> List[dict]:
    """Helper to get participant info"""
    users = await db.users.find(
        {"id": {"$in": participant_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "username": 1}
    ).to_list(len(participant_ids))
    return [{"id": u["id"], "display_name": u.get("display_name", u["username"]), "avatar_url": u.get("avatar_url")} for u in users]

@api_router.get("/conversations")
async def get_user_conversations(user: dict = Depends(get_current_user)):
    """Get all conversations for the current user"""
    conversations = await db.conversations.find(
        {"participant_ids": user["id"]},
        {"_id": 0}
    ).sort("updated_at", -1).to_list(100)
    
    result = []
    for conv in conversations:
        participants = await get_conversation_participants(conv["participant_ids"])
        
        # Get unread count
        read_record = await db.conversation_reads.find_one({
            "conversation_id": conv["id"],
            "user_id": user["id"]
        })
        
        unread_count = 0
        if read_record and read_record.get("last_read_at"):
            unread_count = await db.messages.count_documents({
                "conversation_id": conv["id"],
                "created_at": {"$gt": read_record["last_read_at"]},
                "sender_id": {"$ne": user["id"]}
            })
        elif read_record:
            unread_count = await db.messages.count_documents({
                "conversation_id": conv["id"],
                "sender_id": {"$ne": user["id"]}
            })
        
        result.append({
            "id": conv["id"],
            "participants": participants,
            "name": conv.get("name"),
            "is_group": conv.get("is_group", False),
            "last_message": conv.get("last_message"),
            "unread_count": unread_count,
            "created_at": conv["created_at"],
            "updated_at": conv.get("updated_at", conv["created_at"])
        })
    
    return {"conversations": result}

@api_router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, user: dict = Depends(get_current_user)):
    """Get a specific conversation"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant of this conversation")
    
    participants = await get_conversation_participants(conv["participant_ids"])
    
    return {
        "id": conv["id"],
        "participants": participants,
        "name": conv.get("name"),
        "is_group": conv.get("is_group", False),
        "last_message": conv.get("last_message"),
        "created_at": conv["created_at"],
        "updated_at": conv.get("updated_at", conv["created_at"])
    }

@api_router.post("/conversations/{conversation_id}/messages", response_model=MessageResponse)
async def send_message(conversation_id: str, data: MessageCreate, user: dict = Depends(get_current_user)):
    """Send a message in a conversation"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant of this conversation")
    
    message_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    
    message_doc = {
        "id": message_id,
        "conversation_id": conversation_id,
        "sender_id": user["id"],
        "text": data.text,
        "read_by": [user["id"]],
        "created_at": now
    }
    
    await db.messages.insert_one(message_doc)
    
    # Update conversation with last message
    last_message = {
        "id": message_id,
        "sender_id": user["id"],
        "sender_display_name": user.get("display_name", user["username"]),
        "text": data.text[:100],  # Preview text
        "created_at": now
    }
    
    await db.conversations.update_one(
        {"id": conversation_id},
        {"$set": {"last_message": last_message, "updated_at": now}}
    )
    
    # Update read timestamp for sender
    await db.conversation_reads.update_one(
        {"conversation_id": conversation_id, "user_id": user["id"]},
        {"$set": {"last_read_at": now}},
        upsert=True
    )
    
    return MessageResponse(
        id=message_id,
        conversation_id=conversation_id,
        sender_id=user["id"],
        sender_display_name=user.get("display_name", user["username"]),
        sender_avatar=user.get("avatar_url"),
        text=data.text,
        read_by=[user["id"]],
        created_at=now
    )

@api_router.get("/conversations/{conversation_id}/messages")
async def get_messages(conversation_id: str, skip: int = 0, limit: int = 50, user: dict = Depends(get_current_user)):
    """Get messages in a conversation"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant of this conversation")
    
    messages = await db.messages.find(
        {"conversation_id": conversation_id},
        {"_id": 0}
    ).sort("created_at", -1).skip(skip).limit(limit).to_list(limit)
    
    # Reverse to get chronological order
    messages = list(reversed(messages))
    
    # Get user info for senders
    sender_ids = list(set([m["sender_id"] for m in messages]))
    users = await db.users.find(
        {"id": {"$in": sender_ids}},
        {"_id": 0, "id": 1, "display_name": 1, "avatar_url": 1, "username": 1}
    ).to_list(len(sender_ids))
    user_map = {u["id"]: u for u in users}
    
    result = []
    for msg in messages:
        sender = user_map.get(msg["sender_id"], {})
        result.append({
            **msg,
            "sender_display_name": sender.get("display_name", sender.get("username", "Unknown")),
            "sender_avatar": sender.get("avatar_url")
        })
    
    # Mark conversation as read
    now = datetime.now(timezone.utc).isoformat()
    await db.conversation_reads.update_one(
        {"conversation_id": conversation_id, "user_id": user["id"]},
        {"$set": {"last_read_at": now}},
        upsert=True
    )
    
    return {"messages": result}

@api_router.post("/conversations/{conversation_id}/read")
async def mark_conversation_read(conversation_id: str, user: dict = Depends(get_current_user)):
    """Mark a conversation as read"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant")
    
    now = datetime.now(timezone.utc).isoformat()
    await db.conversation_reads.update_one(
        {"conversation_id": conversation_id, "user_id": user["id"]},
        {"$set": {"last_read_at": now}},
        upsert=True
    )
    
    return {"message": "Marked as read"}

@api_router.post("/conversations/{conversation_id}/participants")
async def add_participant(conversation_id: str, user_id: str, user: dict = Depends(get_current_user)):
    """Add a participant to a group chat"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if not conv.get("is_group"):
        raise HTTPException(status_code=400, detail="Cannot add participants to a DM")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant")
    
    if user_id in conv["participant_ids"]:
        raise HTTPException(status_code=400, detail="User already in conversation")
    
    # Verify user exists
    new_user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not new_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    await db.conversations.update_one(
        {"id": conversation_id},
        {"$push": {"participant_ids": user_id}}
    )
    
    # Add read record for new participant
    await db.conversation_reads.insert_one({
        "conversation_id": conversation_id,
        "user_id": user_id,
        "last_read_at": None
    })
    
    return {"message": f"{new_user.get('display_name', new_user['username'])} added to conversation"}

@api_router.delete("/conversations/{conversation_id}/leave")
async def leave_conversation(conversation_id: str, user: dict = Depends(get_current_user)):
    """Leave a group conversation"""
    conv = await db.conversations.find_one({"id": conversation_id}, {"_id": 0})
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    
    if not conv.get("is_group"):
        raise HTTPException(status_code=400, detail="Cannot leave a DM. Delete the conversation instead.")
    
    if user["id"] not in conv["participant_ids"]:
        raise HTTPException(status_code=403, detail="Not a participant")
    
    # Remove user from participants
    new_participants = [p for p in conv["participant_ids"] if p != user["id"]]
    
    if len(new_participants) < 2:
        # Delete conversation if less than 2 participants remain
        await db.conversations.delete_one({"id": conversation_id})
        await db.messages.delete_many({"conversation_id": conversation_id})
        await db.conversation_reads.delete_many({"conversation_id": conversation_id})
        return {"message": "Conversation deleted (no participants remaining)"}
    
    await db.conversations.update_one(
        {"id": conversation_id},
        {"$set": {"participant_ids": new_participants}}
    )
    
    await db.conversation_reads.delete_one({
        "conversation_id": conversation_id,
        "user_id": user["id"]
    })
    
    return {"message": "Left the conversation"}

@api_router.get("/messages/unread-count")
async def get_unread_message_count(user: dict = Depends(get_current_user)):
    """Get total unread message count across all conversations"""
    conversations = await db.conversations.find(
        {"participant_ids": user["id"]},
        {"_id": 0, "id": 1}
    ).to_list(100)
    
    total_unread = 0
    for conv in conversations:
        read_record = await db.conversation_reads.find_one({
            "conversation_id": conv["id"],
            "user_id": user["id"]
        })
        
        if read_record and read_record.get("last_read_at"):
            count = await db.messages.count_documents({
                "conversation_id": conv["id"],
                "created_at": {"$gt": read_record["last_read_at"]},
                "sender_id": {"$ne": user["id"]}
            })
        else:
            count = await db.messages.count_documents({
                "conversation_id": conv["id"],
                "sender_id": {"$ne": user["id"]}
            })
        
        total_unread += count
    
    return {"unread_count": total_unread}

# ============== ADMIN ENDPOINTS ==============

# Default admin credentials (should be changed in production)
ADMIN_EMAIL = "admin@worldtalentarena.com"
ADMIN_PASSWORD = "admin123"

@api_router.post("/admin/setup")
async def setup_admin():
    """Create default admin account if it doesn't exist"""
    existing = await db.users.find_one({"email": ADMIN_EMAIL})
    if existing:
        # Update to admin if not already
        await db.users.update_one({"email": ADMIN_EMAIL}, {"$set": {"is_admin": True}})
        return {"message": "Admin account already exists", "email": ADMIN_EMAIL}
    
    admin_id = str(uuid.uuid4())
    admin_user = {
        "id": admin_id,
        "email": ADMIN_EMAIL,
        "username": "admin",
        "display_name": "Platform Admin",
        "password_hash": hash_password(ADMIN_PASSWORD),
        "avatar_url": None,
        "wallet_balance": 0.0,
        "total_votes_received": 0,
        "total_wins": 0,
        "is_contestant": False,
        "is_admin": True,
        "registered_tournaments": [],
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.users.insert_one(admin_user)
    return {"message": "Admin account created", "email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}

@api_router.get("/admin/dashboard")
async def admin_dashboard(admin: dict = Depends(get_admin_user)):
    """Get admin dashboard stats"""
    total_users = await db.users.count_documents({})
    total_competitions = await db.competitions.count_documents({})
    total_tournaments = await db.tournaments.count_documents({})
    pending_withdrawals = await db.withdrawals.count_documents({"status": "pending"})
    
    # Platform revenue
    revenue_pipeline = [{"$group": {"_id": None, "total": {"$sum": "$amount"}}}]
    revenue_result = await db.platform_revenue.aggregate(revenue_pipeline).to_list(1)
    total_revenue = revenue_result[0]["total"] if revenue_result else 0
    
    # Recent activity
    recent_users = await db.users.find({}, {"_id": 0, "password_hash": 0}).sort("created_at", -1).limit(5).to_list(5)
    recent_competitions = await db.competitions.find({}, {"_id": 0}).sort("created_at", -1).limit(5).to_list(5)
    
    return {
        "stats": {
            "total_users": total_users,
            "total_competitions": total_competitions,
            "total_tournaments": total_tournaments,
            "pending_withdrawals": pending_withdrawals,
            "total_revenue": total_revenue
        },
        "recent_users": recent_users,
        "recent_competitions": recent_competitions
    }

@api_router.get("/admin/users")
async def admin_get_users(
    page: int = 1,
    limit: int = 20,
    search: Optional[str] = None,
    admin: dict = Depends(get_admin_user)
):
    """Get all users with pagination"""
    query = {}
    if search:
        query = {"$or": [
            {"username": {"$regex": search, "$options": "i"}},
            {"email": {"$regex": search, "$options": "i"}},
            {"display_name": {"$regex": search, "$options": "i"}}
        ]}
    
    skip = (page - 1) * limit
    users = await db.users.find(query, {"_id": 0, "password_hash": 0}).skip(skip).limit(limit).to_list(limit)
    total = await db.users.count_documents(query)
    
    return {"users": users, "total": total, "page": page, "pages": (total + limit - 1) // limit}

@api_router.put("/admin/users/{user_id}")
async def admin_update_user(
    user_id: str,
    is_admin: Optional[bool] = None,
    is_banned: Optional[bool] = None,
    wallet_balance: Optional[float] = None,
    admin: dict = Depends(get_admin_user)
):
    """Update user properties"""
    updates = {}
    if is_admin is not None:
        updates["is_admin"] = is_admin
    if is_banned is not None:
        updates["is_banned"] = is_banned
    if wallet_balance is not None:
        updates["wallet_balance"] = wallet_balance
    
    if updates:
        await db.users.update_one({"id": user_id}, {"$set": updates})
    
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
    return user

@api_router.delete("/admin/users/{user_id}")
async def admin_delete_user(user_id: str, admin: dict = Depends(get_admin_user)):
    """Delete a user"""
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="Cannot delete yourself")
    
    await db.users.delete_one({"id": user_id})
    await db.competitions.delete_many({"contestant_id": user_id})
    await db.votes.delete_many({"user_id": user_id})
    
    return {"message": "User deleted"}

@api_router.get("/admin/competitions")
async def admin_get_competitions(
    page: int = 1,
    limit: int = 20,
    status: Optional[str] = None,
    admin: dict = Depends(get_admin_user)
):
    """Get all competitions"""
    query = {}
    if status:
        query["status"] = status
    
    skip = (page - 1) * limit
    competitions = await db.competitions.find(query, {"_id": 0}).skip(skip).limit(limit).to_list(limit)
    total = await db.competitions.count_documents(query)
    
    return {"competitions": competitions, "total": total, "page": page}

@api_router.put("/admin/competitions/{comp_id}")
async def admin_update_competition(
    comp_id: str,
    status: Optional[str] = None,
    admin: dict = Depends(get_admin_user)
):
    """Update competition status"""
    updates = {}
    if status:
        updates["status"] = status
    
    if updates:
        await db.competitions.update_one({"id": comp_id}, {"$set": updates})
    
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    return comp

@api_router.delete("/admin/competitions/{comp_id}")
async def admin_delete_competition(comp_id: str, admin: dict = Depends(get_admin_user)):
    """Delete a competition"""
    comp = await db.competitions.find_one({"id": comp_id}, {"_id": 0})
    if comp:
        # Update category count
        await db.categories.update_one({"id": comp["category_id"]}, {"$inc": {"active_competitions": -1}})
    
    await db.competitions.delete_one({"id": comp_id})
    return {"message": "Competition deleted"}

@api_router.get("/admin/withdrawals")
async def admin_get_withdrawals(
    status: str = "pending",
    page: int = 1,
    limit: int = 20,
    admin: dict = Depends(get_admin_user)
):
    """Get all withdrawals"""
    query = {"status": status} if status != "all" else {}
    
    skip = (page - 1) * limit
    withdrawals = await db.withdrawals.find(query, {"_id": 0}).skip(skip).limit(limit).to_list(limit)
    total = await db.withdrawals.count_documents(query)
    
    # Add user info to each withdrawal
    for w in withdrawals:
        user = await db.users.find_one({"id": w["user_id"]}, {"_id": 0, "password_hash": 0})
        w["user"] = user
    
    return {"withdrawals": withdrawals, "total": total, "page": page}

@api_router.put("/admin/withdrawals/{withdrawal_id}")
async def admin_process_withdrawal(
    withdrawal_id: str,
    status: str,
    admin: dict = Depends(get_admin_user)
):
    """Process a withdrawal (approve/reject)"""
    withdrawal = await db.withdrawals.find_one({"id": withdrawal_id}, {"_id": 0})
    if not withdrawal:
        raise HTTPException(status_code=404, detail="Withdrawal not found")
    
    if withdrawal["status"] != "pending":
        raise HTTPException(status_code=400, detail="Withdrawal already processed")
    
    if status == "completed":
        await db.withdrawals.update_one(
            {"id": withdrawal_id},
            {"$set": {"status": "completed", "processed_at": datetime.now(timezone.utc).isoformat()}}
        )
    elif status == "rejected":
        # Refund the amount
        await db.users.update_one({"id": withdrawal["user_id"]}, {"$inc": {"wallet_balance": withdrawal["amount"]}})
        await db.withdrawals.update_one(
            {"id": withdrawal_id},
            {"$set": {"status": "rejected", "processed_at": datetime.now(timezone.utc).isoformat()}}
        )
    else:
        raise HTTPException(status_code=400, detail="Invalid status. Use 'completed' or 'rejected'")
    
    return {"message": f"Withdrawal {status}"}

@api_router.get("/admin/revenue")
async def admin_get_revenue(admin: dict = Depends(get_admin_user)):
    """Get platform revenue breakdown"""
    # By type
    type_pipeline = [{"$group": {"_id": "$type", "total": {"$sum": "$amount"}, "count": {"$sum": 1}}}]
    by_type = await db.platform_revenue.aggregate(type_pipeline).to_list(10)
    
    # Total
    total_pipeline = [{"$group": {"_id": None, "total": {"$sum": "$amount"}}}]
    total_result = await db.platform_revenue.aggregate(total_pipeline).to_list(1)
    total = total_result[0]["total"] if total_result else 0
    
    # Recent transactions
    recent = await db.platform_revenue.find({}, {"_id": 0}).sort("created_at", -1).limit(20).to_list(20)
    
    return {
        "total": total,
        "by_type": by_type,
        "recent_transactions": recent
    }

@api_router.get("/admin/tournaments")
async def admin_get_tournaments(admin: dict = Depends(get_admin_user)):
    """Get all tournaments"""
    tournaments = await db.tournaments.find({}, {"_id": 0}).to_list(100)
    return tournaments

@api_router.post("/admin/tournaments/fix-max-participants")
async def admin_fix_tournament_max_participants(admin: dict = Depends(get_admin_user)):
    """Fix all tournaments to have 32 max participants"""
    result = await db.tournaments.update_many(
        {"max_participants": {"$lt": 32}},
        {"$set": {"max_participants": 32}}
    )
    return {
        "message": f"Updated {result.modified_count} tournaments to 32 max participants",
        "modified_count": result.modified_count
    }

@api_router.post("/admin/tournaments/reset-prize-pools")
async def admin_reset_prize_pools(admin: dict = Depends(get_admin_user)):
    """Reset prize pools to reflect actual registrations (80% of fees)"""
    tournaments = await db.tournaments.find({}, {"_id": 0}).to_list(100)
    updated = 0
    
    for t in tournaments:
        # Calculate correct prize pool: 80% of registration_fee × current_participants
        current_participants = t.get("current_participants", 0)
        registration_fee = t.get("registration_fee", 10.0)
        correct_prize_pool = current_participants * registration_fee * (1 - PLATFORM_FEE_PERCENT)
        
        # Only update if different
        if t.get("prize_pool", 0) != correct_prize_pool:
            await db.tournaments.update_one(
                {"id": t["id"]},
                {"$set": {"prize_pool": correct_prize_pool}}
            )
            updated += 1
    
    return {
        "message": f"Reset prize pools for {updated} tournaments",
        "updated_count": updated,
        "note": "Prize pool = 80% of registration fees (20% goes to platform)"
    }

@api_router.post("/admin/tournaments/seed-tiers")
async def admin_seed_tier_tournaments(admin: dict = Depends(get_admin_user)):
    """Seed Advance ($50) and Elite ($100) tier tournaments for existing categories"""
    categories = await db.categories.find({}, {"_id": 0}).to_list(100)
    
    # First, fix existing tournaments without tier
    await db.tournaments.update_many(
        {"tier": {"$exists": False}},
        {"$set": {"tier": "Standard"}}
    )
    await db.tournaments.update_many(
        {"registration_fee": 10.0, "tier": {"$ne": "Standard"}},
        {"$set": {"tier": "Standard"}}
    )
    
    # Check which tiers already exist
    existing = await db.tournaments.find({}, {"_id": 0, "category_id": 1, "tier": 1}).to_list(200)
    existing_keys = set()
    for t in existing:
        tier = t.get("tier", "Standard")
        existing_keys.add(f"{t['category_id']}_{tier}")
    
    new_tiers = [
        {"name": "Advance", "fee": 50.0, "suffix": "Pro League"},
        {"name": "Elite", "fee": 100.0, "suffix": "Grand Masters"},
    ]
    
    created = []
    for cat in categories[:5]:  # First 5 categories
        for tier in new_tiers:
            key = f"{cat['id']}_{tier['name']}"
            if key not in existing_keys:
                t_id = str(uuid.uuid4())
                tournament = {
                    "id": t_id,
                    "name": f"{cat['name']} {tier['suffix']}",
                    "category_id": cat["id"],
                    "category_name": cat["name"],
                    "tier": tier["name"],
                    "status": "registration",
                    "registration_fee": tier["fee"],
                    "prize_pool": 0.0,
                    "max_participants": 32,
                    "current_participants": 0,
                    "registered_users": [],
                    "contestants": [],
                    "start_date": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                    "rounds": [],
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                await db.tournaments.insert_one(tournament)
                created.append({"name": tournament["name"], "tier": tier["name"], "fee": tier["fee"]})
    
    return {
        "message": f"Created {len(created)} new tier tournaments",
        "created": created
    }

@api_router.post("/admin/tournaments")
async def admin_create_tournament(
    name: str,
    category_id: str,
    registration_fee: float,
    max_participants: int,
    start_date: str,
    tier: str = "Standard",
    admin: dict = Depends(get_admin_user)
):
    """Create a new tournament"""
    category = await db.categories.find_one({"id": category_id}, {"_id": 0})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    
    if tier not in ["Standard", "Advance", "Elite"]:
        tier = "Standard"
    
    tournament_id = str(uuid.uuid4())
    tournament = {
        "id": tournament_id,
        "name": name,
        "category_id": category_id,
        "category_name": category["name"],
        "tier": tier,
        "status": "registration",
        "registration_fee": registration_fee,
        "prize_pool": 0,
        "max_participants": max_participants,
        "current_participants": 0,
        "registered_users": [],
        "contestants": [],
        "start_date": start_date,
        "rounds": [],
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    await db.tournaments.insert_one(tournament)
    tournament.pop('_id', None)  # Remove MongoDB's _id before returning
    return tournament

@api_router.put("/admin/tournaments/{tournament_id}")
async def admin_update_tournament(
    tournament_id: str,
    status: Optional[str] = None,
    admin: dict = Depends(get_admin_user)
):
    """Update tournament status"""
    updates = {}
    if status:
        updates["status"] = status
    
    if updates:
        await db.tournaments.update_one({"id": tournament_id}, {"$set": updates})
    
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    return tournament

# ============== ROOT ==============

@api_router.get("/")
async def root():
    return {"message": "World Talent Arena API", "version": "1.0.0"}

# Serve uploaded files
from fastapi.responses import FileResponse

@api_router.get("/uploads/videos/{filename}")
async def serve_video(filename: str):
    filepath = UPLOAD_DIR / "videos" / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(filepath, media_type="video/mp4")

@api_router.get("/uploads/thumbnails/{filename}")
async def serve_thumbnail(filename: str):
    filepath = UPLOAD_DIR / "thumbnails" / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    return FileResponse(filepath)

@api_router.get("/uploads/avatars/{filename}")
async def serve_avatar(filename: str):
    filepath = UPLOAD_DIR / "avatars" / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Avatar not found")
    return FileResponse(filepath)

@api_router.post("/upload/avatar")
async def upload_avatar(file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    """Upload a profile avatar image"""
    # Validate file type
    allowed_types = ["image/jpeg", "image/png", "image/gif", "image/webp"]
    if file.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Invalid file type. Only JPEG, PNG, GIF, and WebP are allowed.")
    
    # Validate file size (max 5MB)
    file_content = await file.read()
    if len(file_content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large. Maximum size is 5MB.")
    
    # Create avatars directory if it doesn't exist
    avatar_dir = UPLOAD_DIR / "avatars"
    avatar_dir.mkdir(parents=True, exist_ok=True)
    
    # Generate unique filename
    file_ext = file.filename.split(".")[-1] if "." in file.filename else "jpg"
    filename = f"{user['id']}_{uuid.uuid4().hex[:8]}.{file_ext}"
    filepath = avatar_dir / filename
    
    # Save file
    async with aiofiles.open(filepath, 'wb') as f:
        await f.write(file_content)
    
    # Update user's avatar_url
    avatar_url = f"/api/uploads/avatars/{filename}"
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {"avatar_url": avatar_url}}
    )
    
    logger.info(f"Avatar uploaded for user {user['id']}: {avatar_url}")
    
    return {"avatar_url": avatar_url, "message": "Avatar uploaded successfully"}

@api_router.get("/download/android-project")
async def download_android_project():
    """Download the Android Studio project ZIP file"""
    filepath = UPLOAD_DIR / "android-studio-project.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Android project not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="WorldTalentArena-Android.zip"
    )

@api_router.get("/download/deployment-package")
async def download_deployment_package():
    """Download the full deployment package with Docker configs"""
    filepath = UPLOAD_DIR / "world-talent-arena-deployment.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Deployment package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-deployment.zip"
    )

@api_router.get("/download/railway-package")
async def download_railway_package():
    """Download Railway-specific deployment package"""
    filepath = UPLOAD_DIR / "world-talent-arena-railway.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Railway package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-railway.zip"
    )

@api_router.get("/download/render-backend")
async def download_render_backend():
    """Download Render backend deployment package"""
    filepath = UPLOAD_DIR / "world-talent-arena-backend-deploy.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Backend package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-backend-deploy.zip"
    )

@api_router.get("/download/render-frontend")
async def download_render_frontend():
    """Download Render frontend deployment package"""
    filepath = UPLOAD_DIR / "world-talent-arena-frontend-deploy.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Frontend package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-frontend-deploy.zip"
    )

@api_router.get("/download/backend")
async def download_backend_deployment():
    """Download backend deployment package (universal)"""
    filepath = UPLOAD_DIR / "world-talent-arena-backend-deploy.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Backend deployment package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-backend-deploy.zip"
    )

@api_router.get("/download/frontend")
async def download_frontend_deployment():
    """Download frontend deployment package (universal)"""
    filepath = UPLOAD_DIR / "world-talent-arena-frontend-deploy.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Frontend deployment package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-frontend-deploy.zip"
    )

@api_router.get("/download/vercel-frontend")
async def download_vercel_frontend():
    """Download Vercel frontend deployment package"""
    filepath = UPLOAD_DIR / "world-talent-arena-vercel-frontend.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Vercel frontend package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-vercel-frontend.zip"
    )

@api_router.get("/download/vercel-backend")
async def download_vercel_backend():
    """Download backend package for Railway/Render (to pair with Vercel frontend)"""
    filepath = UPLOAD_DIR / "world-talent-arena-vercel-backend.zip"
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Backend package not found")
    return FileResponse(
        filepath, 
        media_type="application/zip",
        filename="world-talent-arena-vercel-backend.zip"
    )

# Include router
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
    # Shutdown scheduler
    if scheduler.running:
        scheduler.shutdown()

# ============== BACKGROUND SCHEDULER ==============

scheduler = AsyncIOScheduler()

async def check_tournament_rounds_job():
    """Background job to check and advance tournament rounds automatically"""
    try:
        logger.info("Running scheduled tournament round check...")
        active_statuses = ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]
        tournaments = await db.tournaments.find({"status": {"$in": active_statuses}}, {"_id": 0}).to_list(100)
        
        results = []
        now = datetime.now(timezone.utc)
        
        for t in tournaments:
            if t.get("round_end_time"):
                end_time = datetime.fromisoformat(t["round_end_time"].replace('Z', '+00:00'))
                if now > end_time:
                    try:
                        # Advance the tournament round
                        await advance_tournament_round_internal(t["id"])
                        results.append({"tournament_id": t["id"], "result": "advanced"})
                        logger.info(f"Tournament {t['id']} ({t['name']}) advanced to next round")
                    except Exception as e:
                        results.append({"tournament_id": t["id"], "error": str(e)})
                        logger.error(f"Error advancing tournament {t['id']}: {str(e)}")
        
        if results:
            logger.info(f"Tournament round check complete: {len(results)} tournaments processed")
        else:
            logger.info("Tournament round check complete: No tournaments needed advancement")
            
    except Exception as e:
        logger.error(f"Error in tournament round check job: {str(e)}")

async def advance_tournament_round_internal(tournament_id: str):
    """Internal function to advance tournament round (used by scheduler)"""
    tournament = await db.tournaments.find_one({"id": tournament_id}, {"_id": 0})
    if not tournament:
        return {"error": "Tournament not found"}
    
    if tournament["status"] not in ["round_1", "round_2", "quarter_finals", "semi_finals", "finals"]:
        return {"error": "Tournament is not in an active round"}
    
    current_round = tournament.get("current_round", 1)
    matchups = tournament.get("current_matchups", [])
    contestants = tournament.get("contestants", [])
    bracket = tournament.get("bracket", [])
    
    # Determine winners for each matchup
    winners = []
    losers = []
    
    for matchup in matchups:
        a = matchup["contestant_a"]
        b = matchup["contestant_b"]
        
        a_gifts = next((c.get("gifts", 0) for c in contestants if c["user_id"] == a["user_id"]), 0)
        b_gifts = next((c.get("gifts", 0) for c in contestants if c["user_id"] == b["user_id"]), 0)
        
        if a["votes"] > b["votes"]:
            winner = a
            loser = b
        elif b["votes"] > a["votes"]:
            winner = b
            loser = a
        else:
            if a_gifts >= b_gifts:
                winner = a
                loser = b
            else:
                winner = b
                loser = a
        
        matchup["winner_id"] = winner["user_id"]
        matchup["status"] = "completed"
        winners.append(winner)
        losers.append(loser)
    
    loser_ids = [loser_entry["user_id"] for loser_entry in losers]
    
    if current_round == 4:
        for c in contestants:
            if c["user_id"] in loser_ids:
                c["status"] = "pending_third_place"
                c["eliminated_round"] = current_round
    else:
        for c in contestants:
            if c["user_id"] in loser_ids:
                c["status"] = "eliminated"
                c["eliminated_round"] = current_round
    
    rounds = tournament.get("rounds", [])
    for r in rounds:
        if r["round_number"] == current_round:
            r["status"] = "completed"
            r["matchups"] = matchups
            break
    
    if current_round == 5:
        # Tournament complete - same logic as advance_tournament_round
        finals_matchup = next((m for m in matchups if m.get("match_type") == "finals"), matchups[0] if matchups else None)
        third_place_matchup = next((m for m in matchups if m.get("match_type") == "third_place"), matchups[1] if len(matchups) > 1 else None)
        
        first_place = None
        second_place = None
        if finals_matchup:
            if finals_matchup.get("winner_id") == finals_matchup["contestant_a"]["user_id"]:
                first_place = finals_matchup["contestant_a"]
                second_place = finals_matchup["contestant_b"]
            else:
                first_place = finals_matchup["contestant_b"]
                second_place = finals_matchup["contestant_a"]
        
        third_place = None
        if third_place_matchup:
            if third_place_matchup.get("winner_id") == third_place_matchup["contestant_a"]["user_id"]:
                third_place = third_place_matchup["contestant_a"]
            else:
                third_place = third_place_matchup["contestant_b"]
        
        tournament_winners = []
        prize_pool = tournament.get("prize_pool", 0)
        prize_distribution = [0.5, 0.3, 0.2]
        
        for i, winner_data in enumerate([first_place, second_place, third_place]):
            if winner_data:
                prize_amount = prize_pool * prize_distribution[i]
                winner_entry = {
                    "user_id": winner_data["user_id"],
                    "display_name": winner_data["display_name"],
                    "avatar_url": winner_data.get("avatar_url"),
                    "rank": i + 1,
                    "prize_won": prize_amount
                }
                tournament_winners.append(winner_entry)
                
                await db.users.update_one(
                    {"id": winner_data["user_id"]},
                    {"$inc": {"wallet_balance": prize_amount, "total_wins": 1 if i == 0 else 0}}
                )
        
        await db.tournaments.update_one(
            {"id": tournament_id},
            {
                "$set": {
                    "status": "completed",
                    "contestants": contestants,
                    "rounds": rounds,
                    "bracket": bracket,
                    "winners": tournament_winners,
                    "completed_at": datetime.now(timezone.utc).isoformat()
                },
                "$unset": {"round_end_time": "", "current_round": "", "current_matchups": ""}
            }
        )
        return {"message": "Tournament completed!", "winners": tournament_winners}
    elif current_round == 4:
        semi_final_losers = losers
        await db.tournaments.update_one(
            {"id": tournament_id},
            {"$set": {"contestants": contestants, "rounds": rounds, "bracket": bracket}}
        )
        await start_tournament_round(tournament_id, 5, semi_final_losers)
        return {"message": "Semi-Finals completed. Starting Finals!"}
    else:
        await db.tournaments.update_one(
            {"id": tournament_id},
            {"$set": {"contestants": contestants, "rounds": rounds, "bracket": bracket}}
        )
        next_round = current_round + 1
        await start_tournament_round(tournament_id, next_round)
        return {"message": f"Round {current_round} completed. Started round {next_round}"}

async def keep_alive_job():
    """Background job to keep server and MongoDB connection alive"""
    try:
        # Ping MongoDB to keep connection alive
        await ensure_db_connection()
        logger.debug("Keep-alive: MongoDB connection verified")
    except Exception as e:
        logger.warning(f"Keep-alive error: {e}")

@app.on_event("startup")
async def startup_event():
    """Start the background scheduler on app startup"""
    # Ensure MongoDB is connected on startup
    try:
        await ensure_db_connection()
        logger.info("MongoDB connection established on startup")
    except Exception as e:
        logger.error(f"MongoDB connection failed on startup: {e}")
    
    # Run tournament check every 5 minutes
    scheduler.add_job(
        check_tournament_rounds_job,
        IntervalTrigger(minutes=5),
        id="tournament_round_check",
        name="Check and advance tournament rounds",
        replace_existing=True
    )
    
    # Keep-alive job every 4 minutes (prevents Render free tier sleep after 15 min)
    scheduler.add_job(
        keep_alive_job,
        IntervalTrigger(minutes=4),
        id="keep_alive",
        name="Keep server and MongoDB alive",
        replace_existing=True
    )
    
    scheduler.start()
    logger.info("Background scheduler started - Tournament check every 5 min, Keep-alive every 4 min")

@app.on_event("shutdown")
async def shutdown_event():
    """Cleanup on shutdown"""
    scheduler.shutdown(wait=False)
    client.close()
    logger.info("Server shutdown complete")
