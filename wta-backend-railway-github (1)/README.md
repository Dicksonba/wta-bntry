# World Talent Arena - Backend API

FastAPI backend for the World Talent Arena platform.

## Deploy to Railway via GitHub

### Step 1: Push to GitHub
```bash
# Create new repo on GitHub, then:
git init
git add .
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/wta-backend.git
git push -u origin main
```

### Step 2: Connect to Railway
1. Go to [railway.app/new](https://railway.app/new)
2. Click **"Deploy from GitHub repo"**
3. Select your `wta-backend` repository
4. Railway will auto-detect Python and deploy!

### Step 3: Add MongoDB Database
1. In your Railway project, click **"+ New"**
2. Select **"Database"** → **"Add MongoDB"**
3. MongoDB will be provisioned automatically

### Step 4: Set Environment Variables
Click your backend service → **Variables** → **Raw Editor**, paste:

```
MONGO_URL=${{MongoDB.MONGO_URL}}
DB_NAME=world_talent_arena
JWT_SECRET_KEY=your-long-random-secret-key-here
JWT_ALGORITHM=HS256
JWT_EXPIRATION_HOURS=24
CORS_ORIGINS=*
```

> **Note:** `${{MongoDB.MONGO_URL}}` auto-links to your Railway MongoDB!

### Step 5: Add Persistent Storage (for uploads)
1. Click your backend service → **Settings**
2. Scroll to **"Mount Volumes"**
3. Add volume:
   - Mount Path: `/app/uploads`
   - Size: 1GB (or more)

### Step 6: Generate Public URL
1. Click your backend service → **Settings**
2. Scroll to **"Networking"**
3. Click **"Generate Domain"**
4. Copy your URL (e.g., `https://wta-backend-production.up.railway.app`)

### Step 7: Test
```bash
curl https://YOUR-URL.up.railway.app/api/health
```

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/health` | Health check |
| `POST /api/auth/register` | Create account |
| `POST /api/auth/login` | Login |
| `GET /api/categories` | List categories |
| `GET /api/tournaments` | List tournaments |
| `GET /api/users/search?q=xxx` | Search users |

## Default Admin
- Email: `admin@worldtalentarena.com`
- Password: `admin123`

## Local Development
```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your values
uvicorn server:app --reload --port 8001
```
