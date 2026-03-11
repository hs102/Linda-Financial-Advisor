# Linda 📊 — AI Financial Advisor (WhatsApp Chatbot)

A Python-based AI financial advisor chatbot that operates via WhatsApp. Linda analyses your crypto and stock portfolios, gives Halal-compliant investment advice, and remembers every conversation.

---

## ✨ Features

| Feature | Description |
|---|---|
| 📸 **Wallet Screenshot Reader** | Send a screenshot of your portfolio — Linda extracts every holding using Gemini Vision |
| 💰 **Live Crypto Prices** | Real-time data from CoinGecko (free tier, no key needed) |
| 📈 **Live Stock Prices** | Real-time data via yfinance |
| 📊 **Trend Analysis** | 7-day, 30-day, and 90-day price history and trends |
| 📰 **News & Events** | Fetches recent headlines for your holdings |
| ☪️ **Halal Compliance** | Flags Haram holdings and suggests Halal alternatives |
| 🧠 **Persistent Memory** | Remembers past conversations, recommendations, and portfolio history per user |
| 🤖 **LangChain Agent** | Smart tool-calling agent that decides what data to fetch and when |
| 💬 **WhatsApp via Twilio** | Full two-way integration — text and images |

---

## 📁 Project Structure

```
Linda-Financial-Advisor/
├── app.py                      # Flask app — Twilio webhook & entry point
├── config.py                   # Central configuration
├── requirements.txt            # Python dependencies
├── .env.template               # Environment variables template
├── .gitignore
├── README.md
├── data/                       # SQLite database (auto-created)
│   └── .gitkeep
├── services/
│   ├── __init__.py
│   ├── agent.py                # LangChain agent with all tools
│   ├── crypto_prices.py        # CoinGecko API client
│   ├── stock_prices.py         # yfinance wrapper
│   ├── gemini_vision.py        # Gemini Vision for screenshot parsing
│   ├── news_search.py          # Google News RSS scraper
│   ├── halal_checker.py        # Halal compliance engine
│   └── memory.py               # SQLite persistent memory
└── utils/
    ├── __init__.py
    └── formatters.py           # WhatsApp message formatting helpers
```

---

## 🚀 Setup Instructions

### 1. Prerequisites

- **Python 3.10+** installed
- A **Google Gemini API key** (free) — [Get one here](https://aistudio.google.com/app/apikey)
- A **Twilio account** (free trial works) — [Sign up here](https://www.twilio.com/try-twilio)
- **ngrok** installed for local development — [Download here](https://ngrok.com/download)

### 2. Clone & Install

```bash
# Clone the repository
git clone <your-repo-url>
cd Linda-Financial-Advisor

# Create a virtual environment
python -m venv venv

# Activate it
# On Windows:
venv\Scripts\activate
# On macOS/Linux:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Configure Environment Variables

```bash
# Copy the template
cp .env.template .env

# Edit .env with your keys
```

Open `.env` and fill in:

```env
GEMINI_API_KEY=your_gemini_api_key_here
TWILIO_ACCOUNT_SID=your_twilio_account_sid_here
TWILIO_AUTH_TOKEN=your_twilio_auth_token_here
TWILIO_WHATSAPP_NUMBER=whatsapp:+14155238886
```

### 4. Run Linda Locally

```bash
python app.py
```

You should see:
```
🚀 Linda Financial Advisor starting on port 5000
   Webhook URL:  http://localhost:5000/webhook
   Test URL:     http://localhost:5000/test
   Health check: http://localhost:5000/
```

### 5. Expose with ngrok (for Twilio)

In a **separate terminal**:

```bash
ngrok http 5000
```

ngrok will output a public URL like:
```
Forwarding   https://abc123.ngrok-free.app -> http://localhost:5000
```

Copy the **https** URL.

### 6. Configure Twilio WhatsApp Sandbox

1. Go to [Twilio Console → Messaging → Try it out → Send a WhatsApp message](https://console.twilio.com/us1/develop/sms/try-it-out/whatsapp-learn)
2. Follow the instructions to join the sandbox (send the join code from your phone)
3. Go to **Sandbox Configuration**
4. Set **"When a message comes in"** to:
   ```
   https://abc123.ngrok-free.app/webhook
   ```
   (Use your actual ngrok URL)
5. Set the HTTP method to **POST**
6. Click **Save**

### 7. Start Chatting! 🎉

Open WhatsApp on your phone and send a message to the Twilio sandbox number. Linda will respond!

---

## 🧪 Local Testing (Without Twilio)

You can test Linda without WhatsApp using the `/test` endpoint:

```bash
# Text message
curl -X POST http://localhost:5000/test \
  -H "Content-Type: application/json" \
  -d '{"user_id": "test_user", "message": "What is the price of BTC?"}'

# Portfolio screenshot
curl -X POST http://localhost:5000/test \
  -H "Content-Type: application/json" \
  -d '{"user_id": "test_user", "image_url": "path/to/screenshot.png"}'
```

On Windows PowerShell:

```powershell
# Text message
Invoke-RestMethod -Uri "http://localhost:5000/test" -Method Post -ContentType "application/json" -Body '{"user_id": "test_user", "message": "What is the price of BTC?"}'
```

---

## 📋 API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Health check |
| `/webhook` | POST | Twilio WhatsApp webhook |
| `/test` | POST | Local testing endpoint (JSON body) |

---

## ☪️ Halal Compliance

Linda automatically checks every holding against known Haram sectors:

| 🚫 Haram Sectors | ✅ Halal Sectors |
|---|---|
| Alcohol | Technology |
| Gambling / Casinos | Healthcare |
| Tobacco | Retail / Consumer Goods |
| Adult Entertainment | Energy |
| Conventional Banking | E-Commerce |
| Weapons / Defense | Food & Beverage (non-alcohol) |

When a Haram holding is detected, Linda will:
1. Flag it with a clear warning
2. Explain why it's Haram
3. Suggest Halal-compliant alternatives

---

## 🧠 Memory System

Linda's memory is stored in a local SQLite database (`data/linda_memory.db`) and includes:

- **Conversation history** — every message sent and received, per user
- **Portfolio snapshots** — timestamped records of portfolio compositions
- **Recommendation log** — every BUY/SELL/HOLD recommendation with the price at the time

Memory is keyed by phone number, so Linda can serve multiple users independently.

---

## 🔧 Tech Stack

| Component | Technology |
|---|---|
| Language | Python 3.10+ |
| Agent Framework | LangChain |
| LLM | Google Gemini 2.0 Flash |
| Vision | Google Gemini Vision |
| WhatsApp | Twilio API |
| Crypto Data | CoinGecko API (free) |
| Stock Data | yfinance |
| Web Server | Flask |
| Database | SQLite |
| News | Google News RSS |

---

## 📄 License

This project is for personal / educational use. Not financial advice.

---

Built with ❤️ — **Linda 📊**
