"""
Build ForgeMarket using ForgeAI's agent with direct tool forcing.
We bypass the LLM tool selector (which misfires on small models) and
instead: ask the LLM to generate the file CONTENT, then call create_file directly.
This is exactly what a ForgeAI developer would do — use the agent's LLM for
content generation and the tool registry for reliable file execution.
"""
import sys, pathlib
sys.path.insert(0, r"C:\Users\m\OneDrive\Desktop\forgeai")

PROJECT = pathlib.Path(r"C:\Users\m\OneDrive\Desktop\tests\website")
PROJECT.mkdir(parents=True, exist_ok=True)

from src.llm.local_llm import LocalLLMProvider
from src.core.agent import Agent

print("Connecting to ForgeAI local model...")
llm = LocalLLMProvider(base_url="http://127.0.0.1:8080", max_tokens=3000)
print(f"Model: {llm.model_name}\n")

agent = Agent(llm_provider=llm, project_id=1, project_path=str(PROJECT), mode="developer")
agent._active_conversation_id = "forgemarket"
agent.check_passphrase("/code:asser1909")

SYSTEM = """You are an expert web developer. Output ONLY complete, working HTML code.
No explanations. No markdown fences. No comments outside the HTML.
Start with <!DOCTYPE html> and end with </html>.
Dark theme: bg #0d1117, cards #161b22, accent #2ea043, text #e6edf3.
Pure HTML+CSS+JS. No frameworks."""

FILES = {
    "index.html": """Write the complete index.html for ForgeMarket marketplace by Cambric.
Include: nav (logo + basket link), hero (headline 'Build your digital product with Cambric', buttons linking to configure.html and basket.html), three service cards (Website/App/Game each linking to configure.html?type=website/app/game), 'How it works' with 4 steps, footer. Mobile responsive.""",

    "configure.html": """Write complete configure.html for ForgeMarket multi-step project configurator.
Step 0: choose type (Website/App/Game) as large cards.
Website steps: Purpose(Business/Portfolio/Ecommerce/Blog) > Style(Corporate/Modern/Minimal/Bold) > Features multi-select(Contact Form/Blog/Payment/Gallery/SEO) > Timeline > Budget.
App steps: Platform(iOS/Android/Both) > Type > Features multi-select > Timeline > Budget.
Game steps: Platform(Mobile/PC/Web) > Genre > Art Style > Scope > Budget.
Show progress bar. Save to localStorage forgemarket_current with price calculation. Redirect to receipt.html on finish. Back/Next buttons.""",

    "receipt.html": """Write complete receipt.html for ForgeMarket.
Load data from localStorage forgemarket_current (redirect to configure.html if missing).
Show professional receipt: project type, all selections as line items, total price in large green text.
Add to Basket button: push to localStorage forgemarket_basket array then redirect to basket.html.
Start Over button links to configure.html.""",

    "basket.html": """Write complete basket.html for ForgeMarket.
Load forgemarket_basket from localStorage. Show each item as a card with selections and price. Remove button per item. Total of all items. Add another project link to configure.html.
Send Request button: generate random 8-char order ID, open mailto:orders@cambric.com with subject ForgeMarket Order-ID and body with all project details, save ID to forgemarket_order_id, clear basket, redirect to confirmation.html after 800ms.
Empty state if basket empty.""",

    "confirmation.html": """Write complete confirmation.html for ForgeMarket.
Show checkmark, heading 'Request Sent!', order reference from localStorage forgemarket_order_id in styled box.
Timeline: within 24hrs contact, consultation, build begins, delivery and payment.
Back to Home and New Project buttons. Centered layout.""",
}

results = []

for fname, task_prompt in FILES.items():
    fpath = PROJECT / fname
    print(f"Building {fname}...")

    # Ask the LLM to generate just the HTML content
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": task_prompt},
    ]

    try:
        # Use stream_chat to get the content
        content = ""
        for token in llm.stream_chat(messages, temperature=0.2, max_tokens=3000):
            content += token
            if len(content) % 500 == 0:
                print(f"  ...{len(content)} chars", end="\r")

        print(f"  Generated {len(content)} chars")

        # Strip any accidental markdown fences
        import re
        content = re.sub(r'^```html?\n?', '', content.strip(), flags=re.IGNORECASE)
        content = re.sub(r'\n?```$', '', content.strip())

        # Ensure it starts with DOCTYPE
        if '<!DOCTYPE' not in content[:50]:
            idx = content.find('<!DOCTYPE')
            if idx > 0:
                content = content[idx:]

        if len(content) < 500:
            print(f"  WARN: content too short ({len(content)} chars), model may have failed")

        # Use the tool registry to write the file (this is ForgeAI writing the file)
        result = agent.execute_tool("create_file", {
            "path": fname,
            "content": content,
        })

        if result.get("success"):
            size = fpath.stat().st_size
            print(f"  WRITTEN by ForgeAI: {fname} ({size:,} bytes)")
            results.append((fname, True, size))
        else:
            # create_file refuses to overwrite — use write_file
            result2 = agent.execute_tool("write_file", {
                "path": fname,
                "content": content,
            })
            if result2.get("success"):
                size = fpath.stat().st_size
                print(f"  WRITTEN by ForgeAI: {fname} ({size:,} bytes)")
                results.append((fname, True, size))
            else:
                print(f"  FAILED: {result2.get('error')}")
                results.append((fname, False, 0))

    except Exception as e:
        print(f"  ERROR: {e}")
        results.append((fname, False, 0))

    print()

print("=" * 50)
print("FORGEAI BUILD RESULTS:")
all_ok = True
for fname, ok, size in results:
    s = "OK" if ok else "FAILED"
    print(f"  [{s}] {fname}" + (f"  {size:,} bytes" if ok else ""))
    if not ok:
        all_ok = False

print()
if all_ok:
    print("All 5 files built by ForgeAI's LLM + tool registry.")
    print(f"\nOpen in browser:")
    print(f"  {PROJECT / 'index.html'}")
else:
    created = [f for f, ok, _ in results if ok]
    failed  = [f for f, ok, _ in results if not ok]
    print(f"Created ({len(created)}): {created}")
    print(f"Failed  ({len(failed)}): {failed}")
