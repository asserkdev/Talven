"""Local visible-workflow guidance for common desktop creative/development apps."""
APP_PROFILES = {
    "Blender": "Use Blender as a visible expert operator: first inspect the current scene, Outliner, mode, active object, and viewport. Make one intentional change at a time, then inspect the viewport and Outliner to verify selection, transform, modifier, material, or render result before continuing. Use standard Blender UI workflows, preserve the existing scene unless asked to replace it, and save/export only to the explicit requested path after confirming the format and target folder.",
    "Web browser": "Operate the visible Chrome, Edge, Firefox, or other browser one page at a time. Inspect the current tab and page before acting, navigate only to an explicitly requested URL or search, and verify the resulting page after every action. Do not submit forms, upload files, publish, send messages, make purchases, change account settings, or sign in unless the user specifically asks for that final action.",
    "VS Code": "Use the editor and visible panels only. Inspect the open file and Problems panel after edits. Do not automate an integrated terminal; use ForgeAI's project terminal instead.",
    "Figma": "Inspect the visible canvas and layers before each action. Build frames/components incrementally, verify layout after every change, and do not publish or share without an explicit request.",
    "Unity": "Inspect the visible Scene, Hierarchy, Inspector, and Console after each action. Stop on unexpected compile errors and return their exact text to the coding workspace.",
    "Photoshop": "Inspect layers and canvas dimensions before editing. Use visible steps and verify the canvas after each operation. Do not overwrite an existing file without an explicit user request.",
}

def profile_names(): return sorted(APP_PROFILES)
