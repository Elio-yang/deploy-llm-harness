# Browser UI releases

## 1.9.1

- Doubled the Qwen Image and MOSS prompt limit to 16,384 UTF-8 bytes for direct entry and `/figure` drafts.
- Show the byte count while editing and block oversized requests before GPU confirmation. Older connections prompt for a reconnect if a large draft would exceed their limit.

## 1.9.0

- Added the MOSS Image Uncensored Q8 option to the private image panel and model picker.
- Enter any whole step count from 1 to 80 in Options or via `--steps`. The 20, 30 and 40 presets remain available as suggestions.
- Use `/figure --model moss` to draft for MOSS or `/figure --model qwen` for Qwen Image. The default remains Qwen Image. The browser checks that the private helper supports the selected engine before sending a draft.
- Both engines use the existing private SSH connection, editable settings, explicit GPU confirmation, one-time image delivery and local PNG download.

## 1.8.0

- Qwen4 receives the supported image settings and layout guidance for an explicit `/figure` turn. Choose automatically or override with `--aspect`, `--steps` and `--seed`.
- The browser separates settings from the image description. The private panel displays the final parameters and allows edits before confirmation.
- Generated PNGs pass through memory only. The server removes its result on first retrieval and expires uncollected images after ten seconds.

## 1.7.1

- Enter `/figure` followed by a description in the Qwen4 composer to draft a figure prompt. Review the completed draft in Qwen Image before confirming generation.
- Added square, landscape and widescreen image sizes. A figure draft starts at 4:3. The private image panel still opens at 1:1 for a manual prompt.

## 1.7.0

- Added private model previews in the model picker. They open the authenticated private panel through the existing SSH shortcut.
- Private model jobs have their own input, confirmation, status, cancellation and in-memory output. No workspace grants, tool access or main-chat messages are passed to the model.
- Readiness is checked separately for each runtime. GPU jobs pause the Qwen4 server only after the existing idle check and restore its two-slot configuration afterwards.

## 1.6.0

- Use Apple system typography and monospaced code, a clean page background, restrained shadows and consistent line icons in chat.
- Simplify the welcome screen, search and thinking controls, model picker, code blocks and docked panels. Keep the existing chat, research and workspace permissions.
- The private workspace helper now displays nested folders and remembers collapsed branches during edits and file-list refreshes.

## 1.5.0

- Added a resizable Workspace sidebar with private SSH sign-in and persistent, per-chat project files. Files can be browsed, previewed, edited, uploaded, downloaded, renamed and deleted.
- Qwen can list and read files, propose new files, edit one unique block or run commands while answering, including in Deep research. The existing agent loop shows results and can use them in the next step.
- Added server-checked permissions. Ask every time is the default. Read only withholds mutations and execution. Ask before changes can approve the rest of a single response. Changing chats or refreshing disconnects tool access.
- Commands use a disposable Linux filesystem, offline system tools, CPU and memory limits, and validated file snapshots. A failed command does not commit changes.

## 1.4.0

- Added **Read full text** to Deep research. The GH reader opens public HTML and PDFs and returns selected passages with section or page links.
- Added source IDs, focused follow-up reads, automatic reading of the first two hits and evidence cards that distinguish body text from abstracts, snippets and blocked documents.
- Preserved ordinary chat and Standard search when no reader tunnel is available. Existing Deep permissions require an explicit update to enable reading.

## 1.3.0

- Open the SSH terminal in a resizable right pane. The pane fills the screen on phones. Hide retains the connected shell, while Disconnect clears its display and ends the connection.
- Added an isolated sign-in form with inline feedback. A missing terminal tunnel now shows recovery instructions.
- Removed the duplicate effort badge next to the model name on phones.
- Includes the Deep research report recovery fix below.

## 1.2.1

- Supply plain evidence records to the planning, review and report steps. Keep structured calls in the search and verification steps.
- Check report text before display. If Qwen returns tool markup, requests another function or returns no answer, retry once using the same evidence and no tools. Keep source cards accessible if both attempts fail.
- Prevent an incomplete tool request at a token limit from ending research before the report.
- Clarify the separate SSH connection for the owner’s private terminal.

## 1.2.0

- Added Deep research to the thinking chooser. Qwen plans searches, checks evidence, and writes the report with progress and cancellation in the same chat.
- Combined the search switch and provider icons into one Web Search control.
- Added the public development log to desktop and mobile Settings, including the terminal, coding workspace pilot and full-text retrieval roadmap.

## 1.1.0

- Added `/model` to choose a model and then a thinking level from the composer.
- Kept draft choices local to the chat and added keyboard and touch controls.
- Sent the explicit Off setting required by the deployed Qwen4 template.

## 1.0.0

- Added per-chat research to Qwen’s existing reply loop. New chats start with research off.
- Added Web, Papers and DOI tools, inline source cards, and links to open Google Search and Google Scholar manually.
- Added unrestricted web search and domain filters with 51 presets and custom websites.
- Added a thinking level indicator, tool icons and a versioned welcome screen.

Deployed by Yang · Co-authored with Codex
