// Directed counterexamples and bit-accurate boundary checks.
// Ref clock is abstract. Serial stimulus changes before the rising edge.
`timescale 1ns/1ps
module tb;
    reg ref_clk = 0, ok = 1, ready = 1, heartbeat = 1;
    reg bclk = 0, ws = 0, live = 0, delayed = 1, want = 0;
    wire permit, selected, data_out;
    integer tests = 0, torn = 0, hybrid = 0, split_pair = 0, k, width, rep;

    progress_watch #(.TIMEOUT_TICKS(50), .MIN_GAP(5)) watchdog
        (ref_clk, ok, ready, heartbeat, permit);
    frame_selector selector (bclk, ws, live, delayed, ok, permit, want,
                              selected, data_out);

    task automatic tick(input reg level);
        begin
            heartbeat = level;
            #1 ref_clk = 1;
            #1 ref_clk = 0;
            #1;
        end
    endtask

    task automatic arm;
        begin
            ok = 0; #1; ready = 1; want = 1; heartbeat = 1; ok = 1;
            repeat (3) tick(1);
            if (permit !== 0) $fatal(1, "startup high");
            ready = 0; tick(1); ready = 1; tick(1);
            if (permit !== 0) $fatal(1, "release triggered");
            tick(0); tick(1);
            if (permit !== 0) $fatal(1, "only one pulse");
            repeat (9) tick(0);
            tick(1);
            if (permit !== 1) $fatal(1, "failed to qualify");
        end
    endtask

    // Opposite test data guarantee any cut that mixes sources is observable.
    // WS goes high on the left LSB and low on the right LSB.
    task automatic frame(input integer bits, input reg original,
                         input integer request_at, input integer cut_at);
        integer i, delayed_bits;
        begin
            delayed_bits = 0;
            for (i = 0; i < 2*bits; i = i+1) begin
                // Vary the pattern across repeats while keeping the sources
                // complementary at every position, even in a full 32-bit slot.
                live = ((rep * 37 + i * 53) >> (i % 7)) & 1;
                delayed = !live;
                ws = (i >= bits-1) && (i < 2*bits-1);
                if (i == request_at) want = !original;
                if (i == cut_at) ok = 0;
                #2 bclk = 1;
                #2;
                if (data_out !== ((original && (cut_at < 0 || i < cut_at)) ? delayed : live))
                    $fatal(1, "split or unexpected bit at %0d", i);
                if (data_out == delayed) delayed_bits = delayed_bits + 1;
                #1 bclk = 0; #2;
            end
            if (delayed_bits != 0 && delayed_bits != 2*bits) torn = torn + 1;
        end
    endtask

    initial begin
        if ($test$plusargs("dump")) begin
            $dumpfile("selector.vcd");
            $dumpvars(0, tb);
        end
        for (rep = 0; rep < 10; rep = rep + 1) begin
            // Frozen high or low must expire with BCLK stopped.
            arm;
            frame(32, 0, -1, -1);
            if (selected !== 1) $fatal(1, "failed to enter delayed");
            repeat (49) tick(rep[0]);
            if (!permit) $fatal(1, "early watchdog");
            tick(1);
            if (permit !== 0 || selected !== 0) $fatal(1, "timeout lost");
            repeat (5) begin
                repeat (9) tick(0); tick(1);
            end
            if (permit !== 0) $fatal(1, "stale ready");
            arm;
            tick(0); tick(1);
            if (permit !== 0) $fatal(1, "implausible retrigger");
            arm;
            frame(16, 0, -1, -1);
            ok = 0; #1;
            if (selected !== 0 || permit !== 0) $fatal(1, "clockless hard reset");
            ok = 1; tick(1);
            if (selected !== 0) $fatal(1, "reselected without qualification");

            for (width = 16; width <= 32; width = width + 8) begin
                for (k = 0; k < 2*width; k = k+1) begin
                    arm;
                    want = 0;
                    frame(width, 0, k, -1);
                    if (k == 2*width-1) frame(width, 0, -1, -1);
                    if (selected !== 1) $fatal(1, "missed delayed boundary");
                    frame(width, 1, k, -1);
                    if (k == 2*width-1) frame(width, 1, -1, -1);
                    if (selected !== 0) $fatal(1, "missed direct boundary");
                    frame(width, 0, -1, -1);
                    tests = tests + 2;

                    // At the channel boundary both individual words can be
                    // valid while the left and right sources disagree.
                    arm;
                    frame(width, 0, -1, -1);
                    frame(width, 1, -1, k);
                    if (selected !== 0) $fatal(1, "hard cut stuck");
                    if (k == width) split_pair = split_pair + 1;
                    else if (k != 0) hybrid = hybrid + 1;
                end
            end
        end
        if (tests != 2880 || torn != 1410 || hybrid != 1380 || split_pair != 30)
            $fatal(1, "unexpected coverage");
        $display("planned=%0d async_positions=1440 mixed_frames=%0d hybrid_words=%0d split_pairs=%0d",
                 tests, torn, hybrid, split_pair);
        $finish;
    end
endmodule
