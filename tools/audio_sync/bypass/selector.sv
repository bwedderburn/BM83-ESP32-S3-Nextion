`timescale 1ns/1ps
// Behavioral reference only. No device ports or place-and-route constraints.
// The supervisor and clock-dead detector must live on a surviving supply.
// hard_ok includes the asynchronous supervisor and independent clock-valid gate.
// All ref_clk inputs other than hard_ok are assumed conditioned for that clock.
module progress_watch #(
    parameter integer TIMEOUT_TICKS = 500,
    parameter integer MIN_GAP = 50
) (
    input wire ref_clk, hard_ok, ready, heartbeat,
    output reg permit
);
    reg ready_was_low, seen_low, first_progress;
    integer age;
    wire rising = heartbeat && seen_low;

    // Clear wins over an edge, including an edge exactly at timeout. Power-up,
    // a lost deadline and an implausibly fast pulse all require a new request.
    always @(posedge ref_clk or negedge hard_ok) begin
        if (!hard_ok || !ready || (first_progress && age >= TIMEOUT_TICKS-1) ||
            (first_progress && rising && age < MIN_GAP-1)) begin
            ready_was_low <= hard_ok && !ready;
            seen_low <= 0;
            first_progress <= 0;
            permit <= 0;
            age <= 0;
        end else if (ready_was_low) begin
            seen_low <= !heartbeat;
            if (rising) begin
                permit <= first_progress;
                first_progress <= 1;
                age <= 0;
            end else if (first_progress) begin
                age <= age + 1;
            end
        end
    end
endmodule

// Standard I2S only. On the first rising edge with WS low the previous
// right slot's last bit still belongs to the old path. Switch on the
// following falling edge. A planned direct request retains valid delayed
// data and permit until direct readback. A hard cut can tear a word.
module frame_selector (
    input wire bclk, ws, live, delayed, hard_ok, permit, want_delay,
    output reg select_delay,
    output wire data_out
);
    wire allow = hard_ok && permit;
    reg previous_ws, last_right, request_meta, request_sync;

    always @(posedge bclk or negedge allow) begin
        if (!allow) begin
            previous_ws <= 0;
            last_right <= 0;
            request_meta <= 0;
            request_sync <= 0;
        end else begin
            previous_ws <= ws;
            last_right <= previous_ws && !ws;
            request_meta <= want_delay;
            request_sync <= request_meta;
        end
    end

    always @(negedge bclk or negedge allow) begin
        if (!allow) select_delay <= 0;
        else if (last_right) select_delay <= request_sync;
    end
    assign data_out = select_delay ? delayed : live;
endmodule
