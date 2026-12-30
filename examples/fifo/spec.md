Write a FIFO for 8-bit words that holds 4 words.

Ports: `clk`, `rst_n` (active low), `push`, `wdata[7:0]`, `pop`, `rdata[7:0]`, `full`, `empty`, `level[2:0]`.

- `push` adds `wdata`. A push into a full FIFO is ignored.
- `pop` removes the oldest word. A pop from an empty FIFO is ignored.
- A push and a pop in the same cycle both happen, also when the FIFO is full.
- `level` is the number of words in the FIFO.
