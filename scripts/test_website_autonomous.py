"""
Drive ForgeAI autonomously to improve the ForgeMarket website.
Uses the real local model. Reports what it actually writes.
"""
import sys, time, pathlib
sys.path.insert(0, r"C:\Users\m\OneDrive\Desktop\forgeai")
sys.stdout.reconfigure(encoding='utf-8')

from src.llm.local_llm import LocalLLMProvider
from src.core.agent import Agent

PROJECT = pathlib.Path(r"C:\Users\m\OneDrive\Desktop\tests\website")

print("=" * 60)
print("ForgeAI Autonomous Website Improvement Test")
print(f"Project: {PROJECT}")
print("=" * 60)

# Check current state
existing = list(PROJECT.glob("*.html"))
print(f"\nExisting files: {[f.name for f in existing]}")
for f in existing:
    print(f"  {f.name}: {f.stat().st_size:,} bytes")
print()

llm = LocalLLMProvider(base_url="http://127.0.0.1:8080", max_tokens=1800)
print(f"Model: {llm.model_name}\n")

agent = Agent(llm_provider=llm, project_id=1, project_path=str(PROJECT), mode="developer")
agent._active_conversation_id = "website-improvement"
agent.check_passphrase("/code:asser1909")


def run(prompt, label):
    print(f"\n{'─'*55}")
    print(f"TASK: {label}")
    print(f"{'─'*55}")
    start = time.time()
    activities = []

    result = agent.run_stream(
        prompt,
        on_activity=lambda a: activities.append(a) or print(f"  > {a}"),
    )

    elapsed = time.time() - start
    response = result.get("response", "")
    success = result.get("success", False)

    print(f"\nStatus: {'OK' if success else 'FAILED'} | Time: {elapsed:.1f}s")
    print(f"Response ({len(response)} chars):")
    print(response[:1200])
    if len(response) > 1200:
        print(f"  ... ({len(response)-1200} more chars)")

    # Show what was written
    after = list(PROJECT.glob("*.html")) + list(PROJECT.rglob("*.css")) + list(PROJECT.rglob("*.js"))
    new_files = [f for f in after if f not in existing]
    if new_files:
        print(f"\nNew files on disk:")
        for f in new_files:
            print(f"  {f.relative_to(PROJECT)}: {f.stat().st_size:,} bytes")
    else:
        # Check for modified files
        print("\nChecking disk for changes...")
        for f in PROJECT.rglob("*.html"):
            print(f"  {f.relative_to(PROJECT)}: {f.stat().st_size:,} bytes")

    return response, result


# Task 1: List the project and understand it
run(
    "List all files in this project using list_files, then read index.html and tell me what improvements you want to make to the UI. Do not make changes yet — just plan.",
    "Project analysis"
)

# Task 2: Create a shared CSS file
run(
    "Create a file called styles.css in this project directory. "
    "It should contain shared CSS variables and styles for all pages of the ForgeMarket website. "
    "Include: CSS custom properties (--bg, --card, --accent, --text, --border, --radius), "
    "base reset styles, nav styles, button styles (.btn-primary, .btn-secondary), "
    "card styles, form input styles, responsive breakpoints, and smooth transitions. "
    "Dark theme: bg #0d1117, card #161b22, accent #2ea043. "
    "Use write_file to create styles.css. Write the complete file now.",
    "Create shared styles.css"
)

# Task 3: Improve index.html
run(
    "Read the current index.html, then write an improved version. "
    "Keep the same content and links but improve: "
    "add a link to styles.css in the head, "
    "add hover animations to the service cards, "
    "add a footer with copyright 2026 Cambric, "
    "improve the hero section with a subtitle tagline. "
    "Write the complete updated index.html using write_file.",
    "Improve index.html"
)

print("\n" + "=" * 60)
print("FINAL STATE OF PROJECT:")
print("=" * 60)
for f in sorted(PROJECT.rglob("*")):
    if f.is_file():
        rel = f.relative_to(PROJECT)
        print(f"  {rel}: {f.stat().st_size:,} bytes")
