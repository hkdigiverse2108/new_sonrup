from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status, BackgroundTasks, UploadFile, File, Query
from fastapi.security import OAuth2PasswordBearer
import hashlib
import os
import smtplib
import shutil
import uuid
from email.message import EmailMessage
from typing import List, Optional
import jwt
import razorpay
import random
from datetime import datetime, timedelta
from dotenv import load_dotenv
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from backend.database import connect_to_mongo, close_mongo_connection, get_database
from backend.models import (
    UserRegister, UserLogin, UserModel, UserUpdate, AddressModel, OrderModel, NewsletterSubscribe,
    HomePageContentModel, AboutPageContentModel, ContactPageContentModel, JournalPageContentModel, PostModel, PolicyModel, ContactSubmissionModel, BroadcastPayload, IntegrationsModel, LoginPageContentModel,
    ForgotPasswordRequest, VerifyOtpRequest, ResetPasswordOtpRequest, ValidateCouponModel
)

load_dotenv()

import time

_CACHE = {}

def get_from_cache(key: str):
    if key in _CACHE:
        val, exp = _CACHE[key]
        if time.time() < exp:
            return val
        del _CACHE[key]
    return None

def set_in_cache(key: str, value, ttl: int = 60):
    _CACHE[key] = (value, time.time() + ttl)

def clear_cache(key_prefix: str = None):
    global _CACHE
    if key_prefix is None:
        _CACHE.clear()
    else:
        keys_to_del = [k for k in _CACHE if k.startswith(key_prefix)]
        for k in keys_to_del:
            del _CACHE[k]

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Connect to MongoDB
    await connect_to_mongo()
    db = get_database()
    if db is not None:
        try:
            await db["product_reviews"].create_index("product_slug")
            await db["products"].create_index("slug", unique=True)
            await db["posts"].create_index("slug", unique=True)
            await db["policies"].create_index("slug", unique=True)
        except Exception as e:
            print(f"[INDEX] Index creation note: {e}")
    yield
    await close_mongo_connection()

JWT_SECRET = os.environ.get("JWT_SECRET", "sonrup_fallback_secret_key_2026_super_secure")
JWT_ALGORITHM = "HS256"

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(days=7))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)

async def get_current_user(token: str = Depends(oauth2_scheme), db=Depends(get_database)):
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    except jwt.PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    
    user = await db["users"].find_one({"email": email})
    if user is None:
        ADMIN_USER = os.getenv("ADMIN_USERNAME", "admin")
        if email == ADMIN_USER:
            return {"email": ADMIN_USER, "name": "Admin User", "is_admin": True, "role": "admin"}
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user
    # Shutdown: Close Connection
    await close_mongo_connection()

app = FastAPI(
    title="Sparkle Stream Cleaner Backend",
    description="FastAPI Backend with MongoDB Connection",
    version="1.0.0",
    lifespan=lifespan
)

# Configure CORS so the frontend can interact with the backend API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Adjust this to specific origins in a production environment
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=500)

@app.get("/")
async def root():
    return {
        "message": "Welcome to Sparkle Stream Cleaner API",
        "status": "online"
    }

@app.post("/api/admin/login")
async def admin_login(payload: dict):
    ADMIN_USER = os.getenv("ADMIN_USERNAME", "admin")
    ADMIN_PASS = os.getenv("ADMIN_PASSWORD", "admin123")
    if payload.get("username") == ADMIN_USER and payload.get("password") == ADMIN_PASS:
        # Issue a simple JWT token with admin flag
        token = jwt.encode(
            {"sub": ADMIN_USER, "admin": True, "exp": datetime.utcnow() + timedelta(hours=12)},
            JWT_SECRET,
            algorithm=JWT_ALGORITHM
        )
        return {"token": token}
    raise HTTPException(status_code=401, detail="Invalid credentials")

@app.get("/health")
async def health_check(db=Depends(get_database)):
    if db is None:
        return {"status": "unhealthy", "mongodb": "disconnected"}
    try:
        # Ping the database to verify connectivity
        await db.command("ping")
        return {
            "status": "healthy",
            "mongodb": "connected"
        }
    except Exception as e:
        return {
            "status": "unhealthy",
            "mongodb": f"error: {str(e)}"
        }

@app.post("/api/test-db")
async def test_db_interaction(db=Depends(get_database)):
    if db is None:
        return {"error": "Database not initialized"}
    try:
        # Insert a test document
        test_collection = db["test_connection"]
        result = await test_collection.insert_one({"message": "Hello from FastAPI!", "status": "success"})
        
        # Read it back
        doc = await test_collection.find_one({"_id": result.inserted_id})
        
        # Delete it to clean up
        await test_collection.delete_one({"_id": result.inserted_id})
        
        return {
            "success": True,
            "message": "Successfully verified write and read operations in MongoDB!",
            "data": {
                "inserted_id": str(result.inserted_id),
                "retrieved_message": doc.get("message")
            }
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e)
        }

@app.get("/api/products")
async def get_products(db=Depends(get_database)):
    cached = get_from_cache("products")
    if cached is not None:
        return cached

    cursor = db["products"].find({}, {"_id": 0}).sort([("order", 1)])
    products = await cursor.to_list(length=100)
    if products:
        slugs = [p["slug"] for p in products if "slug" in p]
        if slugs:
            pipeline = [
                {"$match": {"product_slug": {"$in": slugs}}},
                {"$group": {
                    "_id": "$product_slug",
                    "count": {"$sum": 1},
                    "avg_rating": {"$avg": "$rating"}
                }}
            ]
            stats_cursor = db["product_reviews"].aggregate(pipeline)
            stats_list = await stats_cursor.to_list(length=len(slugs))
            stats_map = {s["_id"]: (s["count"], s["avg_rating"]) for s in stats_list}

            for p in products:
                slug = p.get("slug")
                if slug in stats_map:
                    count, avg = stats_map[slug]
                    p["reviews"] = count
                    p["rating"] = round(avg, 1)
                else:
                    p["reviews"] = 0
                    p["rating"] = 5.0
        else:
            for p in products:
                p["reviews"] = 0
                p["rating"] = 5.0

    set_in_cache("products", products, ttl=60)
    return products

@app.get("/api/products/{slug}")
async def get_product(slug: str, db=Depends(get_database)):
    cache_key = f"product:{slug}"
    cached = get_from_cache(cache_key)
    if cached is not None:
        return cached

    product = await db["products"].find_one({"slug": slug}, {"_id": 0})
    if product:
        pipeline = [
            {"$match": {"product_slug": slug}},
            {"$group": {
                "_id": "$product_slug",
                "count": {"$sum": 1},
                "avg_rating": {"$avg": "$rating"}
            }}
        ]
        stats_cursor = db["product_reviews"].aggregate(pipeline)
        stats_list = await stats_cursor.to_list(length=1)
        if stats_list:
            product["reviews"] = stats_list[0]["count"]
            product["rating"] = round(stats_list[0]["avg_rating"], 1)
        else:
            product["reviews"] = 0
            product["rating"] = 5.0
        set_in_cache(cache_key, product, ttl=60)
    return product

@app.get("/api/flavours")
async def get_flavours(db=Depends(get_database)):
    cached = get_from_cache("flavours")
    if cached is not None:
        return cached
    cursor = db["flavours"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("flavours", res, ttl=60)
    return res

@app.get("/api/goals")
async def get_goals(db=Depends(get_database)):
    cached = get_from_cache("goals")
    if cached is not None:
        return cached
    cursor = db["goals"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("goals", res, ttl=60)
    return res

@app.get("/api/reviews")
async def get_reviews(db=Depends(get_database)):
    cached = get_from_cache("reviews")
    if cached is not None:
        return cached
    cursor = db["reviews"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("reviews", res, ttl=60)
    return res

@app.get("/api/product-reviews")
async def get_product_reviews(db=Depends(get_database)):
    cursor = db["product_reviews"].find()
    reviews = []
    async for r in cursor:
        r["_id"] = str(r["_id"])
        reviews.append(r)
    return reviews

@app.get("/api/faqs")
async def get_faqs(db=Depends(get_database)):
    cached = get_from_cache("faqs")
    if cached is not None:
        return cached
    cursor = db["faqs"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("faqs", res, ttl=60)
    return res

@app.get("/api/posts")
async def get_posts(db=Depends(get_database)):
    cached = get_from_cache("posts")
    if cached is not None:
        return cached
    cursor = db["posts"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("posts", res, ttl=60)
    return res

@app.get("/api/posts/{slug}")
async def get_post(slug: str, db=Depends(get_database)):
    cache_key = f"post:{slug}"
    cached = get_from_cache(cache_key)
    if cached is not None:
        return cached
    res = await db["posts"].find_one({"slug": slug}, {"_id": 0})
    if res:
        set_in_cache(cache_key, res, ttl=60)
    return res

@app.get("/api/policies")
async def get_policies(db=Depends(get_database)):
    cached = get_from_cache("policies")
    if cached is not None:
        return cached
    cursor = db["policies"].find({}, {"_id": 0})
    res = await cursor.to_list(length=100)
    set_in_cache("policies", res, ttl=60)
    return res

@app.get("/api/policies/{slug}")
async def get_policy(slug: str, db=Depends(get_database)):
    cache_key = f"policy:{slug}"
    cached = get_from_cache(cache_key)
    if cached is not None:
        return cached
    res = await db["policies"].find_one({"slug": slug}, {"_id": 0})
    if res:
        set_in_cache(cache_key, res, ttl=60)
    return res

from datetime import datetime

@app.post("/api/contact")
async def submit_contact(data: ContactSubmissionModel, db=Depends(get_database)):
    submission = data.dict()
    submission["createdAt"] = datetime.utcnow().isoformat() + "Z"
    await db["contact_messages"].insert_one(submission)
    return {"message": "Contact submission received successfully"}

@app.get("/api/brand-values")
async def get_brand_values(db=Depends(get_database)):
    cursor = db["brand_values"].find({}, {"_id": 0})
    return await cursor.to_list(length=100)

@app.get("/api/milestones")
async def get_milestones(db=Depends(get_database)):
    cursor = db["milestones"].find({}, {"_id": 0})
    return await cursor.to_list(length=100)

@app.put("/api/admin/content/home")
async def update_home_content(content: HomePageContentModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["home_content"].replace_one({}, content.dict(), upsert=True)
    clear_cache("home_content")
    return {"message": "Home content updated successfully"}

@app.put("/api/admin/content/about")
async def update_about_content(content: AboutPageContentModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["about_content"].replace_one({}, content.dict(), upsert=True)
    clear_cache("about_content")
    return {"message": "About content updated successfully"}

@app.put("/api/admin/content/contact")
async def update_contact_content(content: ContactPageContentModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["contact_content"].replace_one({}, content.dict(), upsert=True)
    clear_cache("contact_content")
    return {"message": "Contact content updated successfully"}

@app.put("/api/admin/content/journal")
async def update_journal_content(content: JournalPageContentModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["journal_content"].replace_one({}, content.dict(), upsert=True)
    clear_cache("journal_content")
    return {"message": "Journal content updated successfully"}

@app.post("/api/admin/posts")
async def create_post(post: PostModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    if await db["posts"].find_one({"slug": post.slug}):
        raise HTTPException(status_code=400, detail="Post with this slug already exists")
    await db["posts"].insert_one(post.dict())
    return {"message": "Post created successfully"}

@app.put("/api/admin/posts/{slug}")
async def update_post(slug: str, post: PostModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    result = await db["posts"].replace_one({"slug": slug}, post.dict())
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Post not found")
    return {"message": "Post updated successfully"}

@app.delete("/api/admin/posts/{slug}")
async def delete_post(slug: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    result = await db["posts"].delete_one({"slug": slug})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Post not found")
    return {"message": "Post deleted successfully"}

@app.post("/api/admin/policies")
async def create_policy(policy: PolicyModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    if await db["policies"].find_one({"slug": policy.slug}):
        raise HTTPException(status_code=400, detail="Policy with this slug already exists")
    await db["policies"].insert_one(policy.dict())
    return {"message": "Policy created successfully"}

@app.put("/api/admin/policies/{slug}")
async def update_policy(slug: str, policy: PolicyModel, db=Depends(get_database), current_user=Depends(get_current_user)):
    result = await db["policies"].replace_one({"slug": slug}, policy.dict())
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Policy not found")
    return {"message": "Policy updated successfully"}

@app.delete("/api/admin/policies/{slug}")
async def delete_policy(slug: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    result = await db["policies"].delete_one({"slug": slug})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Policy not found")
    return {"message": "Policy deleted successfully"}

@app.get("/api/admin/contacts")
async def get_contacts(db=Depends(get_database), current_user=Depends(get_current_user)):
    cursor = db["contact_messages"].find({}).sort("createdAt", -1)
    contacts = []
    async for doc in cursor:
        doc["_id"] = str(doc["_id"])
        contacts.append(doc)
    return contacts

from bson import ObjectId

@app.delete("/api/admin/contacts/{id}")
async def delete_contact(id: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    try:
        result = await db["contact_messages"].delete_one({"_id": ObjectId(id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Inquiry not found")
        return {"message": "Inquiry deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid ID: {str(e)}")

@app.get("/api/admin/customers")
async def get_customers(db=Depends(get_database), current_user=Depends(get_current_user)):
    cursor = db["users"].find({})
    customers = []
    async for doc in cursor:
        # Extract registration date from MongoDB ObjectId
        doc["createdAt"] = doc["_id"].generation_time.isoformat()
        doc["_id"] = str(doc["_id"])
        if "password_hash" in doc:
            del doc["password_hash"]
        customers.append(doc)
    return customers

@app.delete("/api/admin/customers/{id}")
async def delete_customer(id: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    try:
        result = await db["users"].delete_one({"_id": ObjectId(id)})
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Customer not found")
        return {"message": "Customer deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid ID: {str(e)}")

@app.post("/api/admin/brand-values")
async def add_brand_value(data: dict, db=Depends(get_database), current_user=Depends(get_current_user)):
    if await db["brand_values"].find_one({"title": data["title"]}):
        raise HTTPException(status_code=400, detail="Brand value already exists")
    await db["brand_values"].insert_one(data)
    return {"message": "Brand value added"}

@app.put("/api/admin/brand-values/{title}")
async def update_brand_value(title: str, data: dict, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["brand_values"].update_one({"title": title}, {"$set": data})
    return {"message": "Brand value updated"}

@app.delete("/api/admin/brand-values/{title}")
async def delete_brand_value(title: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["brand_values"].delete_one({"title": title})
    return {"message": "Brand value deleted"}

@app.post("/api/admin/milestones")
async def add_milestone(data: dict, db=Depends(get_database), current_user=Depends(get_current_user)):
    if await db["milestones"].find_one({"year": data["year"]}):
        raise HTTPException(status_code=400, detail="Milestone for this year already exists")
    await db["milestones"].insert_one(data)
    return {"message": "Milestone added"}

@app.put("/api/admin/milestones/{year}")
async def update_milestone(year: str, data: dict, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["milestones"].update_one({"year": year}, {"$set": data})
    return {"message": "Milestone updated"}

@app.delete("/api/admin/milestones/{year}")
async def delete_milestone(year: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["milestones"].delete_one({"year": year})
    return {"message": "Milestone deleted"}

@app.get("/api/content/login")
async def get_login_content(db=Depends(get_database)):
    content = await db["login_content"].find_one({}, {"_id": 0})
    if not content:
        content = LoginPageContentModel().dict()
        await db["login_content"].insert_one(content)
        content = await db["login_content"].find_one({}, {"_id": 0})
    return content

@app.get("/api/content/home")
async def get_home_content(db=Depends(get_database)):
    cached = get_from_cache("home_content")
    if cached is not None:
        return cached
    content = await db["home_content"].find_one({}, {"_id": 0})
    if not content:
        raise HTTPException(status_code=404, detail="Home content not found")
    set_in_cache("home_content", content, ttl=60)
    return content

@app.get("/api/content/about")
async def get_about_content(db=Depends(get_database)):
    cached = get_from_cache("about_content")
    if cached is not None:
        return cached
    content = await db["about_content"].find_one({}, {"_id": 0})
    if not content:
        content = AboutPageContentModel().dict()
        await db["about_content"].insert_one(content)
        content = await db["about_content"].find_one({}, {"_id": 0})
    set_in_cache("about_content", content, ttl=60)
    return content

@app.get("/api/content/contact")
async def get_contact_content(db=Depends(get_database)):
    cached = get_from_cache("contact_content")
    if cached is not None:
        return cached
    content = await db["contact_content"].find_one({}, {"_id": 0})
    if not content:
        content = ContactPageContentModel().dict()
        await db["contact_content"].insert_one(content)
        content = await db["contact_content"].find_one({}, {"_id": 0})
    else:
        # Repopulate default fields (like socials) if they expand in schema
        content = ContactPageContentModel(**content).dict()
    set_in_cache("contact_content", content, ttl=60)
    return content

@app.get("/api/content/journal")
async def get_journal_content(db=Depends(get_database)):
    cached = get_from_cache("journal_content")
    if cached is not None:
        return cached
    content = await db["journal_content"].find_one({}, {"_id": 0})
    if not content:
        content = JournalPageContentModel().dict()
        await db["journal_content"].insert_one(content)
        content = await db["journal_content"].find_one({}, {"_id": 0})
    set_in_cache("journal_content", content, ttl=60)
    return content

@app.get("/api/settings/integrations")
async def get_integrations_settings(db=Depends(get_database)):
    cached = get_from_cache("integrations")
    if cached is not None:
        return cached
    content = await db["integrations"].find_one({}, {"_id": 0})
    if not content:
        content = IntegrationsModel().model_dump()
        await db["integrations"].insert_one(content)
        content = await db["integrations"].find_one({}, {"_id": 0})
    dump = IntegrationsModel(**content).model_dump()
    dump["delhivery_api_token"] = "***" if dump.get("delhivery_api_token") else ""
    dump["razorpay_key_secret"] = "***" if dump.get("razorpay_key_secret") else ""
    set_in_cache("integrations", dump, ttl=60)
    return dump

@app.get("/api/posts")
async def get_posts(db=Depends(get_database)):
    return await db["posts"].find({}, {"_id": 0}).to_list(None)

@app.get("/api/posts/{slug}")
async def get_post(slug: str, db=Depends(get_database)):
    post = await db["posts"].find_one({"slug": slug}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    return post

# -------------------------------------------------------------------
# Auth & User Endpoints
# -------------------------------------------------------------------





def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()

@app.post("/api/auth/register")
async def register_user(req: UserRegister, db=Depends(get_database)):
    existing = await db["users"].find_one({"email": req.email})
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    user = UserModel(
        email=req.email,
        name=req.name,
        password_hash=hash_password(req.password),
        phone=req.phone or "",
        addresses=[],
        orders=[]
    )
    await db["users"].insert_one(user.model_dump())
    
    token = create_access_token({"sub": user.email})
    return {"access_token": token, "token_type": "bearer"}

@app.post("/api/auth/login")
async def login_user(req: UserLogin, db=Depends(get_database)):
    user = await db["users"].find_one({"email": req.email})
    if not user or user["password_hash"] != hash_password(req.password):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    
    token = create_access_token({"sub": user["email"]})
    return {"access_token": token, "token_type": "bearer"}

@app.post("/api/auth/forgot-password")
async def forgot_password(req: ForgotPasswordRequest, background_tasks: BackgroundTasks, db=Depends(get_database)):
    user = await db["users"].find_one({"email": req.email})
    if not user:
        # Return success even if not found to prevent email enumeration
        return {"success": True, "message": "If that email exists, an OTP has been sent."}
    
    otp = str(random.randint(100000, 999999))
    expires_at = datetime.utcnow() + timedelta(minutes=10)
    
    await db["otps"].replace_one(
        {"email": req.email},
        {"email": req.email, "otp": otp, "expires_at": expires_at},
        upsert=True
    )
    
    subject = "Your Password Reset OTP"
    body = f"""\
<h2 style="margin: 0 0 16px 0; font-family: 'Plus Jakarta Sans', sans-serif; font-size: 20px; font-weight: 800; line-height: 1.25; color: #3E332A; letter-spacing: -0.02em;">Password Reset Request</h2>
<p style="margin: 0 0 12px 0; font-size: 15px; line-height: 1.5; color: #5c534c;">Hi there,</p>
<p style="margin: 0 0 16px 0; font-size: 15px; line-height: 1.5; color: #5c534c;">Please use the following One-Time Password (OTP) to reset your <strong>Sonrup</strong> account password:</p>
<div style="text-align: center; margin: 20px 0;"><div style="background-color: #faf9f6; border: 2px dashed #D5B066; color: #3E332A; padding: 12px 28px; font-size: 32px; font-weight: 800; letter-spacing: 6px; border-radius: 12px; display: inline-block; font-family: 'Plus Jakarta Sans', monospace; line-height: 1;">{otp}</div></div>
<p style="margin: 0 0 4px 0; font-size: 15px; line-height: 1.5; color: #5c534c; border-top: 1px solid #e5e1dc; padding-top: 16px; margin-top: 20px;">Stay healthy,</p>
<p style="margin: 0; font-size: 15px; line-height: 1.5; font-weight: 800; color: #3E332A;">The Sonrup Team</p>
"""
    
    background_tasks.add_task(send_custom_email, req.email, subject, body)
    return {"success": True, "message": "If that email exists, an OTP has been sent."}

@app.post("/api/auth/verify-otp")
async def verify_otp(req: VerifyOtpRequest, db=Depends(get_database)):
    otp_doc = await db["otps"].find_one({"email": req.email})
    if not otp_doc or otp_doc["otp"] != req.otp:
        raise HTTPException(status_code=400, detail="Invalid OTP")
        
    if datetime.utcnow() > otp_doc["expires_at"]:
        raise HTTPException(status_code=400, detail="OTP has expired")
        
    return {"success": True, "message": "OTP verified successfully"}

@app.post("/api/auth/reset-password")
async def reset_password(req: ResetPasswordOtpRequest, db=Depends(get_database)):
    otp_doc = await db["otps"].find_one({"email": req.email})
    if not otp_doc or otp_doc["otp"] != req.otp:
        raise HTTPException(status_code=400, detail="Invalid OTP")
        
    if datetime.utcnow() > otp_doc["expires_at"]:
        raise HTTPException(status_code=400, detail="OTP has expired")
        
    # Update password
    await db["users"].update_one(
        {"email": req.email},
        {"$set": {"password_hash": hash_password(req.new_password)}}
    )
    
    # Delete OTP to prevent reuse
    await db["otps"].delete_one({"email": req.email})
    
    return {"success": True, "message": "Password reset successfully"}

@app.get("/api/auth/me")
async def get_my_profile(current_user=Depends(get_current_user), db=Depends(get_database)):
    orders_cursor = db["orders"].find({"customer_email": current_user["email"]}, {"_id": 0}).sort("_id", -1)
    user_orders = await orders_cursor.to_list(length=100)
    return {
        "email": current_user["email"],
        "name": current_user["name"],
        "phone": current_user.get("phone", ""),
        "addresses": current_user.get("addresses", []),
        "orders": user_orders
    }

@app.put("/api/user/profile")
async def update_my_profile(req: UserUpdate, current_user=Depends(get_current_user), db=Depends(get_database)):
    update_data = {}
    if req.name is not None:
        update_data["name"] = req.name
    if req.phone is not None:
        update_data["phone"] = req.phone
    if req.email is not None and req.email != current_user["email"]:
        # Check if new email already exists
        existing = await db["users"].find_one({"email": req.email})
        if existing:
            raise HTTPException(status_code=400, detail="Email already in use")
        update_data["email"] = req.email
        
    if not update_data:
        return {"success": True}
        
    result = await db["users"].update_one({"email": current_user["email"]}, {"$set": update_data})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
        
    return {"success": True}

@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...), current_user=Depends(get_current_user)):
    # Check if user is admin (assuming role field, defaulting to non-admin if missing)
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Not authorized")
        
    upload_dir = os.path.join(os.getcwd(), "backend", "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    
    ext = file.filename.split(".")[-1].lower()
    raw_bytes = await file.read()
    unique_id = uuid.uuid4().hex
    
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(raw_bytes))
        if im.width > 1920 or im.height > 1920:
            im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
            
        unique_filename = f"{unique_id}.webp"
        file_path = os.path.join(upload_dir, unique_filename)
        
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            im.save(file_path, "WEBP", quality=85, optimize=True)
        else:
            im = im.convert("RGB")
            im.save(file_path, "WEBP", quality=85, optimize=True)
    except Exception:
        unique_filename = f"{unique_id}.{ext}"
        file_path = os.path.join(upload_dir, unique_filename)
        with open(file_path, "wb") as buffer:
            buffer.write(raw_bytes)
        
    api_url = os.getenv("VITE_API_URL", "")
    return {"url": f"{api_url}/uploads/{unique_filename}"}

@app.post("/api/user/addresses")
async def sync_my_addresses(addresses: List[AddressModel], current_user=Depends(get_current_user), db=Depends(get_database)):
    result = await db["users"].update_one(
        {"email": current_user["email"]},
        {"$set": {"addresses": [a.model_dump() for a in addresses]}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
    return {"success": True}

@app.post("/api/coupons/validate")
async def validate_coupon(req: ValidateCouponModel, db=Depends(get_database)):
    code_upper = req.code.strip().upper()
    if not code_upper:
        raise HTTPException(status_code=400, detail="Please enter a coupon code.")
        
    coupon = await db["coupons"].find_one({"code": code_upper})
    if not coupon:
        raise HTTPException(status_code=404, detail="Invalid coupon code.")
        
    if not coupon.get("is_active", True):
        raise HTTPException(status_code=400, detail="This coupon code is inactive.")
        
    expiry = coupon.get("expiry_date")
    if expiry:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if expiry < today_str:
            raise HTTPException(status_code=400, detail="This coupon has expired.")
            
    usage_limit = coupon.get("usage_limit")
    used_count = coupon.get("used_count", 0)
    if usage_limit is not None and used_count >= usage_limit:
        raise HTTPException(status_code=400, detail="This coupon usage limit has been reached.")
        
    min_amount = coupon.get("min_order_amount", 0.0) or 0.0
    if req.subtotal < min_amount:
        raise HTTPException(
            status_code=400, 
            detail=f"Minimum order amount of Rs. {min_amount:g} required to use coupon {code_upper}."
        )
        
    disc_type = coupon.get("discount_type", "percentage")
    disc_val = float(coupon.get("discount_value", 0.0))
    
    if disc_type == "percentage":
        discount_amount = round((req.subtotal * disc_val) / 100.0, 2)
        max_cap = coupon.get("max_discount_amount")
        if max_cap is not None and max_cap > 0 and discount_amount > max_cap:
            discount_amount = float(max_cap)
    else:
        discount_amount = round(min(disc_val, req.subtotal), 2)
        
    final_total = max(0.0, round(req.subtotal - discount_amount, 2))
    
    return {
        "valid": True,
        "code": code_upper,
        "discount_type": disc_type,
        "discount_value": disc_val,
        "discount_amount": discount_amount,
        "final_total": final_total,
        "message": f"Coupon '{code_upper}' applied successfully!"
    }

@app.post("/api/orders")
async def create_order(order: OrderModel, db=Depends(get_database)):
    order_dict = order.model_dump()
    await db["orders"].insert_one(order_dict)
    
    if order.coupon_code:
        await db["coupons"].update_one(
            {"code": order.coupon_code.strip().upper()},
            {"$inc": {"used_count": 1}}
        )
    
    # Generate a token so the user can immediately view their orders without needing an OTP
    access_token_expires = timedelta(days=30)
    token = create_access_token(data={"sub": order.customer_email}, expires_delta=access_token_expires)
    
    return {"success": True, "order_id": order.id, "token": token}


async def get_delhivery_tracking_info(awb: str, db):
    try:
        import httpx
        integrations = await db["integrations"].find_one({}) or {}
        token = integrations.get("delhivery_api_token")
        if not token:
            return None
        
        url = f"https://track.delhivery.com/api/v1/packages/json/?waybill={awb}&token={token}"
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, timeout=8.0)
            if resp.status_code == 200:
                data = resp.json()
                shipment_list = data.get("ShipmentData", [])
                if shipment_list and "Shipment" in shipment_list[0]:
                    shipment = shipment_list[0]["Shipment"]
                    status_obj = shipment.get("Status", {}) or {}
                    
                    scans_raw = shipment.get("Scans", []) or []
                    scans = []
                    for s in scans_raw:
                        sd = s.get("ScanDetail", {})
                        if sd:
                            scans.append({
                                "scan": sd.get("Scan") or sd.get("ScanType", ""),
                                "time": sd.get("ScanDateTime", "") or sd.get("StatusDateTime", ""),
                                "location": sd.get("ScannedLocation", "") or sd.get("StatusLocation", ""),
                                "instructions": sd.get("Instructions", "")
                            })
                    
                    scans = sorted(scans, key=lambda x: x["time"] or "", reverse=True)
                    current_status = status_obj.get("Status") or shipment.get("StatusType") or "Manifested"
                    
                    return {
                        "awb": shipment.get("AWB", awb),
                        "reference_no": shipment.get("ReferenceNo", ""),
                        "status": current_status,
                        "status_type": status_obj.get("StatusType", ""),
                        "status_code": status_obj.get("StatusCode", ""),
                        "instructions": status_obj.get("Instructions", ""),
                        "status_location": status_obj.get("StatusLocation", ""),
                        "status_time": status_obj.get("StatusDateTime", ""),
                        "pickup_date": shipment.get("PickUpDate"),
                        "pickedup_date": shipment.get("PickedupDate"),
                        "expected_delivery": shipment.get("ExpectedDeliveryDate") or shipment.get("PromisedDeliveryDate"),
                        "delivery_date": shipment.get("DeliveryDate"),
                        "first_attempt_date": shipment.get("FirstAttemptDate"),
                        "received_by": status_obj.get("RecievedBy", ""),
                        "origin": shipment.get("Origin", ""),
                        "destination": shipment.get("Destination", ""),
                        "order_type": shipment.get("OrderType", ""),
                        "invoice_amount": shipment.get("InvoiceAmount") or shipment.get("CODAmount"),
                        "quantity": shipment.get("Quantity", "1"),
                        "sender_name": shipment.get("SenderName") or shipment.get("PickupLocation", ""),
                        "consignee": shipment.get("Consignee", {}),
                        "consignee_city": (shipment.get("Consignee") or {}).get("City", ""),
                        "scans": scans
                    }
    except Exception as e:
        print("[DELHIVERY TRACKING FETCH ERROR]", str(e))
    return None

def map_delhivery_to_main_status(delhivery_status: str, current_status: str = "Shipped") -> str:
    if not delhivery_status:
        return current_status
    
    ds = str(delhivery_status).strip().lower()

    # Delivered status variations from Delhivery API (e.g. "Delivered", "DL", "Delivered to consignee")
    if "delivered" in ds or ds in ["dl", "delivered"]:
        return "Delivered"
    
    # Cancellation / RTO status variations from Delhivery
    if any(k in ds for k in ["cancelled", "canceled", "rto", "returned", "return to origin", "lost"]):
        return "Cancelled"
    
    # Active shipping / in-transit statuses
    if any(k in ds for k in ["in transit", "in-transit", "dispatched", "out for delivery", "pickup scheduled", "manifested", "picked up"]):
        if current_status in ["Processing", "Shipped"]:
            return "Shipped"

    return current_status

async def sync_delhivery_status_for_order(order: dict, db) -> dict:
    awb = order.get("delhivery_awb")
    if not awb:
        return order
    
    try:
        live_tracking = await get_delhivery_tracking_info(awb, db)
        if live_tracking and live_tracking.get("status"):
            new_delhivery_status = live_tracking["status"]
            current_main_status = order.get("status", "Shipped")
            new_main_status = map_delhivery_to_main_status(new_delhivery_status, current_main_status)
            
            updates = {}
            if new_delhivery_status != order.get("delhivery_status"):
                updates["delhivery_status"] = new_delhivery_status
                order["delhivery_status"] = new_delhivery_status
                
            if new_main_status != current_main_status:
                updates["status"] = new_main_status
                order["status"] = new_main_status
                
            if updates:
                await db["orders"].update_one({"id": order["id"]}, {"$set": updates})
    except Exception as e:
        print(f"[DELHIVERY SYNC ERROR for {order.get('id')}]:", str(e))
            
    return order

@app.get("/api/track-order")
async def track_order(query: str = Query(...), db=Depends(get_database)):
    clean_query = query.strip()
    # Search by Order ID or AWB in DB
    order = await db["orders"].find_one(
        {"$or": [{"id": clean_query}, {"delhivery_awb": clean_query}]}, 
        {"_id": 0}
    )
    
    if order:
        awb = order.get("delhivery_awb")
        if awb:
            live_tracking = await get_delhivery_tracking_info(awb, db)
            if live_tracking:
                order["delhivery_tracking"] = live_tracking
                if live_tracking.get("status"):
                    new_delhivery_status = live_tracking["status"]
                    new_main_status = map_delhivery_to_main_status(new_delhivery_status, order.get("status", "Shipped"))
                    
                    updates = {}
                    if new_delhivery_status != order.get("delhivery_status"):
                        updates["delhivery_status"] = new_delhivery_status
                        order["delhivery_status"] = new_delhivery_status
                        
                    if new_main_status != order.get("status"):
                        updates["status"] = new_main_status
                        order["status"] = new_main_status
                        
                    if updates:
                        await db["orders"].update_one(
                            {"id": order["id"]},
                            {"$set": updates}
                        )
        return order
        
    # If not found in DB, check if clean_query is a raw Delhivery AWB number
    live_tracking = await get_delhivery_tracking_info(clean_query, db)
    if live_tracking and (live_tracking.get("status") or live_tracking.get("scans")):
        main_st = map_delhivery_to_main_status(live_tracking.get("status", ""), "Shipped")
        return {
            "id": live_tracking.get("awb", clean_query),
            "date": live_tracking.get("status_time", ""),
            "status": main_st,
            "delhivery_awb": clean_query,
            "delhivery_status": live_tracking.get("status"),
            "delhivery_tracking": live_tracking,
            "items": [],
            "total": 0
        }
        
    raise HTTPException(status_code=404, detail="Order not found. Please check your Order ID or AWB number.")

from fastapi import Request

@app.post("/api/delhivery-webhook")
async def delhivery_webhook(request: Request, db=Depends(get_database)):
    try:
        body = await request.json()
        awb = body.get("waybill") or body.get("awb") or body.get("AWB") or (body.get("Shipment") or {}).get("AWB")
        status = body.get("status") or body.get("Status") or (body.get("Status") or {}).get("Status")
        
        if awb and status:
            order = await db["orders"].find_one({"delhivery_awb": str(awb)})
            if order:
                new_main_status = map_delhivery_to_main_status(str(status), order.get("status", "Shipped"))
                await db["orders"].update_one(
                    {"id": order["id"]},
                    {"$set": {"delhivery_status": str(status), "status": new_main_status}}
                )
                return {"success": True, "updated": order["id"], "new_status": new_main_status}
        return {"success": True, "message": "Webhook received"}
    except Exception as e:
        print("[DELHIVERY WEBHOOK ERROR]", str(e))
        return {"success": False, "error": str(e)}

from pydantic import BaseModel

class RazorpayCreateOrderRequest(BaseModel):
    amount: float
    currency: str = "INR"

@app.post("/api/razorpay/create-order")
async def create_razorpay_order(data: RazorpayCreateOrderRequest, db=Depends(get_database)):
    integrations = await db["integrations"].find_one({}) or {}
    
    if not integrations.get("razorpay_active", True):
        raise HTTPException(status_code=400, detail="Online payment is currently disabled")

    key_id = integrations.get("razorpay_key_id")
    key_secret = integrations.get("razorpay_key_secret")

    if not key_id or not key_secret:
        raise HTTPException(status_code=400, detail="Razorpay credentials not configured")

    client = razorpay.Client(auth=(key_id, key_secret))
    try:
        order = client.order.create({
            "amount": int(data.amount * 100), # Amount in paise
            "currency": data.currency,
            "payment_capture": "1"
        })
        return {"order_id": order["id"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class RazorpayVerifyRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str

@app.post("/api/razorpay/verify")
async def verify_razorpay_payment(data: RazorpayVerifyRequest, db=Depends(get_database)):
    integrations = await db["integrations"].find_one({}) or {}
    key_id = integrations.get("razorpay_key_id")
    key_secret = integrations.get("razorpay_key_secret")

    if not key_id or not key_secret:
        raise HTTPException(status_code=400, detail="Razorpay credentials not configured")

    client = razorpay.Client(auth=(key_id, key_secret))
    try:
        client.utility.verify_payment_signature({
            "razorpay_order_id": data.razorpay_order_id,
            "razorpay_payment_id": data.razorpay_payment_id,
            "razorpay_signature": data.razorpay_signature
        })
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=400, detail="Invalid payment signature")


# -------------------------------------------------------------------
# Newsletter Endpoint
# -------------------------------------------------------------------

def send_welcome_email(email_address: str):
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = os.environ.get("SMTP_USER")
    smtp_pass = os.environ.get("SMTP_PASS")
    frontend_url = os.environ.get("FRONTEND_URL", "")
    
    if not smtp_host or not smtp_user or not smtp_pass:
        print("SMTP credentials not configured.")
        return

    msg = EmailMessage()
    msg["Subject"] = "Welcome to the Sonrup Gummy Club! 🎉"
    msg["From"] = f"Sonrup <{smtp_user}>"
    msg["To"] = email_address

    # Plain text fallback
    msg.set_content(f"Welcome to the Gummy Club! 🎉\n\nHi there,\n\nWe're thrilled to welcome you to the Sonrup family! You're now set for early access to our newest real-fruit flavours, exclusive offers, and expert wellness tips.\n\nShop our gummies now: {frontend_url}/shop\n\nStay healthy,\nThe Sonrup Team")

    # HTML content
    html_content = f"""\
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700;800&display=swap" rel="stylesheet">
        <!--[if mso]>
        <style type="text/css">
            body, table, td, a {{ font-family: Arial, Helvetica, sans-serif !important; }}
        </style>
        <![endif]-->
    </head>
    <body style="margin: 0; padding: 0; background-color: #ffffff; font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; color: #3E332A;">
        <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #ffffff; padding: 30px 0;">
            <tr>
                <td align="center">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 560px; background-color: #ffffff;">
                        <!-- Header -->
                        <tr>
                            <td align="center" style="padding: 20px 0 40px 0; text-align: center;">
                                <a href="{frontend_url}" style="text-decoration: none; display: inline-block;">
                                    <span style="font-family: 'Plus Jakarta Sans', Arial, sans-serif; font-size: 26px; font-weight: 800; letter-spacing: -0.5px; line-height: 1; color: #3E332A; text-decoration: none; display: inline-block;">
                                        s<span style="color: #D5B066;">o</span>n<span style="color: #D5B066;">rup</span><sup style="font-size: 10px; color: #8c857e; font-weight: 600; vertical-align: super; margin-left: 1px;">TM</sup>
                                    </span>
                                </a>
                            </td>
                        </tr>
                        
                        <!-- Content -->
                        <tr>
                            <td style="padding: 0 20px 10px 20px; font-size: 16px; line-height: 1.6; color: #5c534c;">
                                <h1 style="margin: 0 0 20px 0; font-family: 'Plus Jakarta Sans', sans-serif; font-size: 24px; font-weight: 800; line-height: 1.25; color: #3E332A; letter-spacing: -0.02em;">Welcome to the Gummy Club! 🎉</h1>
                                <p style="margin: 0 0 16px 0;">Hi there,</p>
                                <p style="margin: 0 0 24px 0;">We're thrilled to welcome you to the <strong>Sonrup</strong> family! You're now set for early access to our newest real-fruit flavours, exclusive offers, and expert daily wellness tips.</p>
                            </td>
                        </tr>
                        
                        <!-- Button -->
                        <tr>
                            <td align="left" style="padding: 10px 20px 40px 20px;">
                                <a href="{frontend_url}/shop" style="background-color: #D5B066; color: #3E332A !important; padding: 14px 38px; text-decoration: none; border-radius: 50px; font-family: 'Plus Jakarta Sans', sans-serif; font-weight: 800; font-size: 13px; text-transform: uppercase; letter-spacing: 1.5px; display: inline-block;">Shop Gummies</a>
                            </td>
                        </tr>
                        
                        <!-- Sign-off -->
                        <tr>
                            <td style="padding: 0 20px 35px 20px; font-size: 16px; line-height: 1.6; color: #5c534c;">
                                <p style="margin: 0 0 4px 0;">Stay healthy,</p>
                                <p style="margin: 0; font-weight: 800; color: #3E332A;">The Sonrup Team</p>
                            </td>
                        </tr>
                        
                        <!-- Footer -->
                        <tr>
                            <td align="center" style="padding: 30px 20px 0 20px; border-top: 1px solid #e5e1dc; font-size: 11px; line-height: 1.5; color: #8c857e; text-align: center;">
                                &copy; 2026 Sonrup. All rights reserved.
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """
    msg.add_alternative(html_content, subtype='html')

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as e:
        print(f"Failed to send email to {email_address}: {e}")

@app.post("/api/newsletter/subscribe")
async def subscribe_newsletter(req: NewsletterSubscribe, background_tasks: BackgroundTasks, db=Depends(get_database)):
    existing = await db["newsletter"].find_one({"email": req.email})
    if not existing:
        await db["newsletter"].insert_one({"email": req.email})
    
    # Always send the welcome email so the user can test multiple times
    background_tasks.add_task(send_welcome_email, req.email)
    
    return {"success": True, "message": "Subscribed successfully"}

def send_custom_email(email_address: str, subject: str, body_text: str):
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = os.environ.get("SMTP_USER", "")
    smtp_pass = os.environ.get("SMTP_PASS", "")
    frontend_url = os.environ.get("FRONTEND_URL", "")

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = f"Sonrup <{smtp_user}>"
    msg['To'] = email_address

    is_html = "<" in body_text and ">" in body_text
    if not is_html:
        paragraphs = body_text.split("\n\n")
        body_html = "".join(f'<p style="margin: 0 0 16px 0;">{p.replace(chr(10), "<br>")}</p>' for p in paragraphs if p.strip())
    else:
        body_html = body_text

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700;800&display=swap" rel="stylesheet">
        <!--[if mso]>
        <style type="text/css">
            body, table, td, a {{ font-family: Arial, Helvetica, sans-serif !important; }}
        </style>
        <![endif]-->
    </head>
    <body style="margin: 0; padding: 0; background-color: #ffffff; font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; color: #3E332A;">
        <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #ffffff; padding: 30px 0;">
            <tr>
                <td align="center">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 560px; background-color: #ffffff;">
                        <!-- Header -->
                        <tr>
                            <td align="center" style="padding: 20px 0 40px 0; text-align: center;">
                                <a href="{frontend_url}" style="text-decoration: none; display: inline-block;">
                                    <span style="font-family: 'Plus Jakarta Sans', Arial, sans-serif; font-size: 26px; font-weight: 800; letter-spacing: -0.5px; line-height: 1; color: #3E332A; text-decoration: none; display: inline-block;">
                                        s<span style="color: #D5B066;">o</span>n<span style="color: #D5B066;">rup</span><sup style="font-size: 10px; color: #8c857e; font-weight: 600; vertical-align: super; margin-left: 1px;">TM</sup>
                                    </span>
                                </a>
                            </td>
                        </tr>
                        
                        <!-- Content -->
                        <tr>
                            <td style="padding: 0 20px; font-size: 16px; line-height: 1.6; color: #5c534c; font-family: 'Plus Jakarta Sans', sans-serif;">
{body_html}
                            </td>
                        </tr>
                        
                        <!-- Footer -->
                        <tr>
                            <td align="center" style="padding: 30px 20px 0 20px; border-top: 1px solid #e5e1dc; font-size: 11px; line-height: 1.5; color: #8c857e; text-align: center;">
                                &copy; {datetime.now().year} Sonrup. All rights reserved.
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """
    msg.add_alternative(html_content, subtype='html')

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as e:
        print(f"Failed to send custom email to {email_address}: {e}")

@app.get("/api/admin/newsletter")
async def get_newsletter_subscribers(db=Depends(get_database), current_user=Depends(get_current_user)):
    cursor = db["newsletter"].find({}, {"_id": 0}).sort("_id", -1)
    return await cursor.to_list(length=1000)

@app.delete("/api/admin/newsletter/{email}")
async def delete_newsletter_subscriber(email: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["newsletter"].delete_one({"email": email})
    return {"message": "Subscriber removed successfully"}

@app.post("/api/admin/newsletter/broadcast")
async def broadcast_email(payload: BroadcastPayload, background_tasks: BackgroundTasks, db=Depends(get_database), current_user=Depends(get_current_user)):
    emails = []
    if payload.target == "subscribers":
        cursor = db["newsletter"].find({}, {"_id": 0, "email": 1})
        emails = [doc["email"] for doc in await cursor.to_list(length=1000)]
    elif payload.target == "inquiries":
        cursor = db["contact_messages"].find({}, {"_id": 0, "email": 1})
        emails = list(set([doc["email"] for doc in await cursor.to_list(length=1000)]))
    
    if not emails:
        raise HTTPException(status_code=400, detail="No recipients found for this target.")
    
    msg["From"] = f"Sonrup <{smtp_user}>"
    msg["To"] = email_address

    # Plain text fallback
    msg.set_content(f"Welcome to the Gummy Club! 🎉\n\nHi there,\n\nWe're thrilled to welcome you to the Sonrup family! You're now set for early access to our newest real-fruit flavours, exclusive offers, and expert wellness tips.\n\nShop our gummies now: {frontend_url}/shop\n\nStay healthy,\nThe Sonrup Team")

    # HTML content
    html_content = f"""\
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700;800&display=swap" rel="stylesheet">
        <!--[if mso]>
        <style type="text/css">
            body, table, td, a {{ font-family: Arial, Helvetica, sans-serif !important; }}
        </style>
        <![endif]-->
    </head>
    <body style="margin: 0; padding: 0; background-color: #ffffff; font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; color: #3E332A;">
        <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #ffffff; padding: 30px 0;">
            <tr>
                <td align="center">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 560px; background-color: #ffffff;">
                        <!-- Header -->
                        <tr>
                            <td align="center" style="padding: 20px 0 40px 0; text-align: center;">
                                <a href="{frontend_url}" style="text-decoration: none; display: inline-block;">
                                    <span style="font-family: 'Plus Jakarta Sans', Arial, sans-serif; font-size: 26px; font-weight: 800; letter-spacing: -0.5px; line-height: 1; color: #3E332A; text-decoration: none; display: inline-block;">
                                        s<span style="color: #D5B066;">o</span>n<span style="color: #D5B066;">rup</span><sup style="font-size: 10px; color: #8c857e; font-weight: 600; vertical-align: super; margin-left: 1px;">TM</sup>
                                    </span>
                                </a>
                            </td>
                        </tr>
                        
                        <!-- Content -->
                        <tr>
                            <td style="padding: 0 20px 10px 20px; font-size: 16px; line-height: 1.6; color: #5c534c;">
                                <h1 style="margin: 0 0 20px 0; font-family: 'Plus Jakarta Sans', sans-serif; font-size: 24px; font-weight: 800; line-height: 1.25; color: #3E332A; letter-spacing: -0.02em;">Welcome to the Gummy Club! 🎉</h1>
                                <p style="margin: 0 0 16px 0;">Hi there,</p>
                                <p style="margin: 0 0 24px 0;">We're thrilled to welcome you to the <strong>Sonrup</strong> family! You're now set for early access to our newest real-fruit flavours, exclusive offers, and expert daily wellness tips.</p>
                            </td>
                        </tr>
                        
                        <!-- Button -->
                        <tr>
                            <td align="left" style="padding: 10px 20px 40px 20px;">
                                <a href="{frontend_url}/shop" style="background-color: #D5B066; color: #3E332A !important; padding: 14px 38px; text-decoration: none; border-radius: 50px; font-family: 'Plus Jakarta Sans', sans-serif; font-weight: 800; font-size: 13px; text-transform: uppercase; letter-spacing: 1.5px; display: inline-block;">Shop Gummies</a>
                            </td>
                        </tr>
                        
                        <!-- Sign-off -->
                        <tr>
                            <td style="padding: 0 20px 35px 20px; font-size: 16px; line-height: 1.6; color: #5c534c;">
                                <p style="margin: 0 0 4px 0;">Stay healthy,</p>
                                <p style="margin: 0; font-weight: 800; color: #3E332A;">The Sonrup Team</p>
                            </td>
                        </tr>
                        
                        <!-- Footer -->
                        <tr>
                            <td align="center" style="padding: 30px 20px 0 20px; border-top: 1px solid #e5e1dc; font-size: 11px; line-height: 1.5; color: #8c857e; text-align: center;">
                                &copy; 2026 Sonrup. All rights reserved.
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """
    msg.add_alternative(html_content, subtype='html')

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as e:
        print(f"Failed to send email to {email_address}: {e}")

@app.post("/api/newsletter/subscribe")
async def subscribe_newsletter(req: NewsletterSubscribe, background_tasks: BackgroundTasks, db=Depends(get_database)):
    existing = await db["newsletter"].find_one({"email": req.email})
    if not existing:
        await db["newsletter"].insert_one({"email": req.email})
    
    # Always send the welcome email so the user can test multiple times
    background_tasks.add_task(send_welcome_email, req.email)
    
    return {"success": True, "message": "Subscribed successfully"}

def send_custom_email(email_address: str, subject: str, body_text: str):
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", 587))
    smtp_user = os.environ.get("SMTP_USER", "")
    smtp_pass = os.environ.get("SMTP_PASS", "")
    frontend_url = os.environ.get("FRONTEND_URL", "")

    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = f"Sonrup <{smtp_user}>"
    msg['To'] = email_address

    is_html = "<" in body_text and ">" in body_text
    if not is_html:
        paragraphs = body_text.split("\n\n")
        body_html = "".join(f'<p style="margin: 0 0 16px 0;">{p.replace(chr(10), "<br>")}</p>' for p in paragraphs if p.strip())
    else:
        body_html = body_text

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700;800&display=swap" rel="stylesheet">
        <!--[if mso]>
        <style type="text/css">
            body, table, td, a {{ font-family: Arial, Helvetica, sans-serif !important; }}
        </style>
        <![endif]-->
    </head>
    <body style="margin: 0; padding: 0; background-color: #ffffff; font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; color: #3E332A;">
        <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #ffffff; padding: 30px 0;">
            <tr>
                <td align="center">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width: 560px; background-color: #ffffff;">
                        <!-- Header -->
                        <tr>
                            <td align="center" style="padding: 20px 0 40px 0; text-align: center;">
                                <a href="{frontend_url}" style="text-decoration: none; display: inline-block;">
                                    <span style="font-family: 'Plus Jakarta Sans', Arial, sans-serif; font-size: 26px; font-weight: 800; letter-spacing: -0.5px; line-height: 1; color: #3E332A; text-decoration: none; display: inline-block;">
                                        s<span style="color: #D5B066;">o</span>n<span style="color: #D5B066;">rup</span><sup style="font-size: 10px; color: #8c857e; font-weight: 600; vertical-align: super; margin-left: 1px;">TM</sup>
                                    </span>
                                </a>
                            </td>
                        </tr>
                        
                        <!-- Content -->
                        <tr>
                            <td style="padding: 0 20px; font-size: 16px; line-height: 1.6; color: #5c534c; font-family: 'Plus Jakarta Sans', sans-serif;">
{body_html}
                            </td>
                        </tr>
                        
                        <!-- Footer -->
                        <tr>
                            <td align="center" style="padding: 30px 20px 0 20px; border-top: 1px solid #e5e1dc; font-size: 11px; line-height: 1.5; color: #8c857e; text-align: center;">
                                &copy; {datetime.now().year} Sonrup. All rights reserved.
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """
    msg.add_alternative(html_content, subtype='html')

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception as e:
        print(f"Failed to send custom email to {email_address}: {e}")

@app.get("/api/admin/newsletter")
async def get_newsletter_subscribers(db=Depends(get_database), current_user=Depends(get_current_user)):
    cursor = db["newsletter"].find({}, {"_id": 0}).sort("_id", -1)
    return await cursor.to_list(length=1000)

@app.delete("/api/admin/newsletter/{email}")
async def delete_newsletter_subscriber(email: str, db=Depends(get_database), current_user=Depends(get_current_user)):
    await db["newsletter"].delete_one({"email": email})
    return {"message": "Subscriber removed successfully"}

@app.post("/api/admin/newsletter/broadcast")
async def broadcast_email(payload: BroadcastPayload, background_tasks: BackgroundTasks, db=Depends(get_database), current_user=Depends(get_current_user)):
    emails = []
    if payload.target == "subscribers":
        cursor = db["newsletter"].find({}, {"_id": 0, "email": 1})
        emails = [doc["email"] for doc in await cursor.to_list(length=1000)]
    elif payload.target == "inquiries":
        cursor = db["contact_messages"].find({}, {"_id": 0, "email": 1})
        emails = list(set([doc["email"] for doc in await cursor.to_list(length=1000)]))
    
    if not emails:
        raise HTTPException(status_code=400, detail="No recipients found for this target.")
    
    for email in emails:
        background_tasks.add_task(send_custom_email, email, payload.subject, payload.message)
        
    return {"message": f"Broadcast started for {len(emails)} recipients."}

# Serve uploaded files statically
os.makedirs("backend/uploads", exist_ok=True)
app.mount("/uploads", StaticFiles(directory="backend/uploads"), name="uploads")
app.mount("/api/uploads", StaticFiles(directory="backend/uploads"), name="api_uploads")

from backend.admin import router as admin_router
app.include_router(admin_router)

# ---------------------------------------------------------
# Content Getters (Public APIs)
# ---------------------------------------------------------
@app.get("/api/content/about")
async def get_about_content(db=Depends(get_database)):
    content = await db["about_content"].find_one({}, {"_id": 0})
    if not content:
        from backend.models import AboutPageContentModel
        content = AboutPageContentModel().model_dump()
    return content

@app.get("/api/content/journal")
async def get_journal_content(db=Depends(get_database)):
    content = await db["journal_content"].find_one({}, {"_id": 0})
    if not content:
        from backend.models import JournalPageContentModel
        content = JournalPageContentModel().model_dump()
    return content

@app.get("/api/posts")
async def get_posts(db=Depends(get_database)):
    cursor = db["posts"].find({}, {"_id": 0})
    posts = await cursor.to_list(length=100)
    
    def safe_rank(x):
        r = x.get("rank")
        try:
            r = int(r)
        except (TypeError, ValueError):
            r = 0
        return r if r > 0 else 9999
        
    # Sort by date descending first (stable sort)
    posts.sort(key=lambda x: x.get("date", "") or "", reverse=True)
    # Then sort by rank ascending
    posts.sort(key=safe_rank)
    
    return posts

@app.get("/api/posts/{slug}")
async def get_post_by_slug(slug: str, db=Depends(get_database)):
    post = await db["posts"].find_one({"slug": slug}, {"_id": 0})
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    return post

@app.get("/api/brand-values")
async def get_brand_values(db=Depends(get_database)):
    cursor = db["brand_values"].find({}, {"_id": 0})
    return await cursor.to_list(length=100)

@app.get("/api/milestones")
async def get_milestones(db=Depends(get_database)):
    cursor = db["milestones"].find({}, {"_id": 0}).sort("year", 1)
    return await cursor.to_list(length=100)
