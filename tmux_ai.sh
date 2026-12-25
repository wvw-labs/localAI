#!/bin/bash

SESSION="localai"

# Get terminal dimensions (fallback to 160x48 if tput fails)
COLS=$(tput cols 2>/dev/null || echo 160)
LINES=$(tput lines 2>/dev/null || echo 48)

# Start detached session with explicit dimensions
tmux new-session -d -s "$SESSION" -x "$COLS" -y "$LINES"

# Create the splits WITHOUT percentage flags (defaults to 50/50)
tmux split-window -v -t "$SESSION:0.0"   # Creates bottom row (Pane 1)
tmux split-window -h -t "$SESSION:0.0"   # Splits top row into 2 panes (Pane 0, 1; bottom becomes Pane 2)
tmux split-window -h -t "$SESSION:0.2"   # Splits bottom row (Pane 2, 3)
tmux split-window -h -t "$SESSION:0.3"   # Splits bottom right (Pane 2, 3, 4)

# Resize rows and columns explicitly to 2/3 top, 1/3 bottom, and 3 equal bottom columns
TOP_HEIGHT=$(( LINES * 2 / 3 ))
COL_WIDTH=$(( COLS / 3 ))

tmux resize-pane -t "$SESSION:0.0" -y "$TOP_HEIGHT"
tmux resize-pane -t "$SESSION:0.2" -x "$COL_WIDTH"
tmux resize-pane -t "$SESSION:0.3" -x "$COL_WIDTH"

# Run your tools in the panes

tmux send-keys -t "$SESSION:0.0" "docker compose exec tools bash" C-m
tmux send-keys -t "$SESSION:0.1" "docker compose exec tools bash" C-m
tmux send-keys -t "$SESSION:0.3" "docker compose exec tools bash" C-m
tmux send-keys -t "$SESSION:0.4" "docker compose exec tools bash" C-m
sleep 1
tmux send-keys -t "$SESSION:0.0" "llama-tui http://llama:8080" C-m
tmux send-keys -t "$SESSION:0.1" "llama-tui http://llama2:8080" C-m

tmux send-keys -t "$SESSION:0.2" "nvtop" C-m
tmux send-keys -t "$SESSION:0.3" "llama-stats http://llama:8080" C-m
tmux send-keys -t "$SESSION:0.4" "llama-stats http://llama2:8080" C-m

# Focus on the 1st panel and attach
tmux select-pane -t "$SESSION:0.0"
tmux attach-session -t "$SESSION"
