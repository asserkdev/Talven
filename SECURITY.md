# Security policy

## Scope

Report security issues in the Talven desktop application, Rust model engine, local tool boundary, bundled launchers, and this repository's first-party source. Third-party model files, llama.cpp binaries, operating-system flaws, and separately configured image or vision providers may be outside Talven's direct control, but suspected integration issues are welcome.

## Reporting

Do **not** open a public issue, publish exploit code, or share credentials, conversations, API keys, or personal data. Open a private security advisory through the repository's **Security** tab, or contact the maintainer through the GitHub owner profile. Include impact, affected version/commit, reproducible steps or a minimal proof of concept, prerequisites, and any suggested mitigation.

## Response

The maintainer aims to acknowledge credible reports within 7 days, assess them, and coordinate a fix or mitigation before public disclosure. Please allow reasonable time to investigate and release a fix.

## Security boundaries

- Managed model endpoints bind to loopback by default.
- The Rust engine stops only recorded Talven-owned model processes.
- Desktop control requires explicit enablement and targets visible apps.
- Tool results, file changes, and completion checks become local evidence; Coach does not treat model confidence as proof.
- Simulation previews a plan without executing it.

Talven is under active development. Use least privilege, review model actions and file changes, protect local data, and never put credentials in project files or chats.
