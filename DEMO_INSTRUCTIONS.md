# Demo Walkthrough Instructions

Follow these steps to run and demo the **Agentic Job Search & Application Portal** from VS Code:

1. **Clear the terminal**
   - Open the integrated terminal in VS Code and run:
     ```powershell
     clear
     ```

2. **Start the portal**
   - Open [`start.ps1`](start.ps1) in the VS Code editor.
   - Click the **Run (Play ▶)** button in the top-right corner of VS Code (or run `.\start.ps1` in the terminal).
   - The script automatically sets up/verifies `.venv`, Node.js, and dependencies, starts the FastAPI server, and opens the portal in your browser.

3. **Refresh the portal page**
   - When `http://127.0.0.1:8000` opens automatically, **refresh the browser tab twice** (after the server finishes booting) so the page and live status indicators load cleanly.

4. **Search for a job role**
   - In the **Job Search & Apply** tab, enter your target role or keywords in **Job Keywords** (e.g., `Python Backend Engineer FastAPI`).
   - *(Optional)* Adjust **Location**, **Max Results**, or **Posted Within**, or upload a resume.
   - Click **Search LinkedIn Jobs** *(or click **Test Agent on Built-in 3-Page Demo Portal** / paste an external portal URL and click **Apply with Agent** for an offline demo)*.

5. **Start automated application**
   - Click **Apply** on a job listing.
   - A Playwright-controlled Chrome browser window opens automatically, navigates to the external career portal, and begins autofilling fields using your profile (`data/personal_info.json`) and LLM matching.

6. **Fill missing details & save for future applications**
   - Whenever the form asks for information not yet in your profile, the **right-side Agent Session drawer** pauses under **Missing Personal Details Needed**.
   - Enter the missing answers in the right pane and click **Save to JSON & Continue**.
   - Your answers are automatically saved to `data/personal_info.json` for future applications and filled into the form.

7. **Approve final submission**
   - Before clicking the final submit button, the agent pauses at **Human Approval Required Before Final Submit** in the right pane.
   - Review the filled-fields summary and screenshot preview, then click **Approve & Submit** to submit the application.
