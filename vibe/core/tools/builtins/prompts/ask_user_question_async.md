Ask the user non-blocking questions with structured options. The call returns immediately with a pending result; continue work that does not depend on the answers. The user's answer arrives later as a user turn that names the original question and callback.

Use this tool only for clarifications that can wait while you do independent work. Use `ask_user_question` when the next step is gated on the answer. You may queue several asynchronous questions; answer each callback once and never poll or repeat a pending call. Root agents only: subagents cannot ask the user.

Make every question self-contained, with a short direct `question`, any needed `context`, and 2-4 clear options. After the call, record the callback ID and the dependent work in your durable plan, then continue independent subtasks. When the answer turn arrives, resume only the work that depended on it; do not replay completed work.
