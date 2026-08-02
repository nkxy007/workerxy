"""
WorkerXY TUI — Global Key Bindings
"""
from textual.binding import Binding

BINDINGS = [
    Binding("ctrl+p",    "command_palette", "Command Palette", show=True),
    Binding("ctrl+c",    "quit",            "Quit",           show=False),
    Binding("q",         "quit",            "Quit",           show=False),
    Binding("j",         "focus_next",      "Next",           show=False),
    Binding("k",         "focus_previous",  "Prev",           show=False),
    Binding("tab",       "focus_next",      "Focus Next",     show=True),
    Binding("shift+tab", "focus_previous",  "Focus Prev",     show=False),
    Binding("1",         "focus_conversation", "Conversation", show=True),
    Binding("2",         "focus_graph",        "Graph",        show=True),
    Binding("3",         "focus_tasks",        "Tasks",        show=True),
    Binding("4",         "focus_logs",         "Logs",         show=True),
    Binding("escape",    "focus_input",        "Back to input", show=True),
    Binding("?",         "help",               "Help",         show=True),
]
