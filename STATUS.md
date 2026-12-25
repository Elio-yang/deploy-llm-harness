# Qwen4 development log

## Available
- **Project workspaces** Use the Workspace sidebar to create a private project for a chat. Browse, preview, upload, edit or download files. Qwen can replace a single matching block and show the change. Server files persist until deleted. A separate SSH helper on port 18084 and explicit connection are required.
- **Sandboxed commands** Connect Qwen to use Python, C/C++, Make, Git and other offline tools while answering. Choose Ask every time, Read only or Ask before changes. Review the exact action before approving it. The sandbox saves regular project files on success. Your home, network, GPUs and Terminal stay outside.
- **Read full text** In Deep research, enable the reader and forward port 18083. The model receives passages from accessible web pages and text PDFs. Expand the source cards for section and page links. Blocked, abstract-only and scanned records are labeled.
- **Chat** Qwen4 35B-A3B runs on GH200 with two inference slots and a 1M context window per slot. Conversations and source cards stay in your browser profile.
- **Thinking** Use /model or the thinking button for Off, Low, High or XHigh. XHigh is the default.
- **Web Search** Off in new chats. Choose Web, Papers or DOI. Search all websites or limit Web to selected domains. Google and Scholar links open on click.
- **Deep research** Choose it in the thinking menu. Approve the sources for this chat. The llama.cpp agent loop helps Qwen plan, search in rounds, check sources and write a report. Use Stop to cancel.
- **Private terminal** Terminal opens beside chat. Start the combined SSH shortcut and sign in with its temporary password. Hide the panel to keep the shell open or Disconnect to end it. Only the deployment owner has access.
- **Coding clients** OpenCode, Codex CLI and Claude Code have completed edit and test tasks with this model. They run separately from chat and have their own permissions and storage.

## In testing
- **Private models** Choose a private preview in /model and use the temporary Workspace code from the existing SSH shortcut. Only verified runtimes are enabled. Private model tasks use separate in-memory inputs and require confirmation before taking the GPU. Keep the tab and tunnel open until the task finishes.
- **Workspace access** Verify SSH reconnect from a physical Mac. Use disposable projects first and check changes before approving additional commands for the same response.
- **OpenCode** Choose the OpenCode engine before connecting to a project. It uses the same Qwen4 model, project actions and file approvals. OpenCode handles one text task at a time. Use the built-in engine for Web Search and Deep research.
- **Terminal reconnect** Verify that the combined chat and terminal connection works after disconnecting and reconnecting a physical Mac.
- **Research quality** Compare citations against the original sources. Web snippets and bibliographic records do not establish the full contents of a paper. Search providers may limit requests.

## Planned
- **File explorer and revisions** Expand the sidebar with pinned files, project-wide change history, side-by-side differences and restoring older versions.
- **Document coverage** Explore OCR for scanned papers, richer table extraction and more open-access sources.
- **Mobile access** Confirm authorized users, HTTPS hosting and institutional sign-in. Try an iPhone web app before deciding on a native app.
- **More models** Evaluate additional coding and media models. Show their capabilities in the model picker and add job controls for long media tasks.

## Versions
- **UI v1.9.1** Qwen Image and MOSS accept prompts up to 16 KiB. A live byte counter shows how much space is available while editing.
- **UI v1.9.0** Choose MOSS Image Uncensored Q8 from the private picker or use /figure --model moss. Type a step count from 1 to 80 in Options or use --steps. Qwen Image remains the default.
- **UI v1.8.0** Qwen4 can recommend a canvas, step count and seed with /figure. Review or edit these settings in the private image panel. Save PNG downloads to your device. The server delivers the image once from memory.
- **UI v1.7.1** Enter /figure followed by a description for an editable Qwen Image prompt. Choose an aspect ratio and confirm the GPU job in the private panel.
- **UI v1.7.0** Added a private model panel and per-job GPU confirmation. The main chat defaults to Qwen4. The original SSH shortcut still carries all browser traffic.
- **UI v1.6.0** Refined the light and dark themes, typography, composer and side panels. Nested project folders stay collapsed across edits in the same chat.
- **UI v1.5.0** Added the Workspace sidebar and sandboxed tools. Qwen can edit a matching block with a compact diff and run tests in this chat. Added an opt-in OpenCode engine.
- **UI v1.4.0** Added website and PDF reading in Deep research, evidence passages and page or section citations.
- **UI v1.3.0** Added a resizable terminal panel with its own sign-in form and fixed a duplicate thinking label that could cover Send on phones.
- **UI v1.2.1** Deep research separates sources from tool instructions and retries malformed reports once without another lookup. Terminal help explains how to restore the private connection.
- **UI v1.2.0** Combined the search controls, added Deep research with progress and introduced this development log.
- **UI v1.1.0** Added the two-step /model chooser and per-chat thinking levels.
- **UI v1.0.0** Added per-chat research tools, site filters, source cards and the versioned welcome screen.
