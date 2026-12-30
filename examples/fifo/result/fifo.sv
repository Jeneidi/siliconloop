module fifo (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       push,
    input  logic [7:0] wdata,
    input  logic       pop,
    output logic [7:0] rdata,
    output logic       full,
    output logic       empty,
    output logic [2:0] level
);

    logic [7:0] mem [0:3];
    logic [1:0] wr_ptr;
    logic [1:0] rd_ptr;
    logic [2:0] count;
    logic       do_pop;
    logic       do_push;

    assign full   = (count == 3'd4);
    assign empty  = (count == 3'd0);
    assign level  = count;

    // A pop is accepted only when the FIFO is not empty.
    assign do_pop  = pop && !empty;
    // A push is accepted if there is room, or if a pop frees a slot this cycle.
    assign do_push = push && (!full || do_pop);

    // Storage array: written on accepted pushes, no reset needed.
    always_ff @(posedge clk) begin
        if (do_push) begin
            mem[wr_ptr] <= wdata;
        end
    end

    // Pointers and occupancy count.
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            wr_ptr <= 2'd0;
            rd_ptr <= 2'd0;
            count  <= 3'd0;
        end else begin
            if (do_push) begin
                wr_ptr <= wr_ptr + 2'd1;
            end
            if (do_pop) begin
                rd_ptr <= rd_ptr + 2'd1;
            end
            count <= count + {2'b00, do_push} - {2'b00, do_pop};
        end
    end

    // Output register: holds the last popped word, reset to 0.
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            rdata <= 8'd0;
        end else if (do_pop) begin
            rdata <= mem[rd_ptr];
        end
    end

endmodule
