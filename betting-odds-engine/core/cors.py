# core/cors.py
# Update ALLOWED_ORIGINS with your Vercel frontend URL before deploying.
# In docker-compose / local, the wildcard is fine.
# In production, lock this down to your exact Vercel domain.

ALLOWED_ORIGINS = [
    "http://localhost:3000",        # Vite dev server
    "http://localhost:5173",        # Vite default port fallback
    "http://127.0.0.1:3000",
    # Add your Vercel URL here after deployment, e.g.:
    # "https://arbs-app.vercel.app",
    # "https://arbs-app-git-main-yourname.vercel.app",
]
