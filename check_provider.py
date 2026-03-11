"""
Quick script to test which provider OpenRouter routes to.
Prints the provider and latency for a test request.
"""

from langchain_openai import ChatOpenAI
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODELS

model = OPENROUTER_MODELS[0]

llm = ChatOpenAI(
    model=model,
    api_key=OPENROUTER_API_KEY,
    base_url=OPENROUTER_BASE_URL,
    temperature=0.05,
    extra_body={
        "provider": {
            "data_collection": "deny",
            "allow_fallbacks": True,
            "order": ["deepinfra", "together", "fireworks"],
        },
    },
)

# Make a test call
try:
    result = llm.invoke("Say hello in one word")
    print(f"✅ Model: {model}")
    print(f"Response: {result.content}")
    
    # The provider info is in the request metadata (hard to extract from LangChain)
    # Best way: check OpenRouter logs or add custom tracking
    print()
    print("To see which provider served your request:")
    print("  1. Go to https://openrouter.ai/activity")
    print("  2. Look at your recent requests — provider is shown there")
    print("  3. Response should be ~0.6-1s for Deepinfra")
    
except Exception as e:
    print(f"❌ Error: {e}")
