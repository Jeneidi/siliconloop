import random
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.push.value = dut.pop.value = dut.wdata.value = 0
    dut.rst_n.value = 0
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def step(dut, words, last, push, pop, data):
    """One clock cycle on the circuit and on a Python model. Returns the word that `rdata` must show."""
    dut.push.value, dut.pop.value, dut.wdata.value = push, pop, data
    await FallingEdge(dut.clk)
    room = len(words) < 4 or pop
    if pop and words:
        last = words.popleft()
    if push and room:
        words.append(data)
    assert dut.level.value == len(words), "level"
    assert dut.empty.value == (not words), "empty"
    assert dut.full.value == (len(words) == 4), "full"
    assert dut.rdata.value == last, "rdata holds the last word that was popped"
    return last


@cocotb.test()
async def test_order(dut):
    await start(dut)
    words, last = deque(), 0
    for data in (11, 22, 33, 44, 55):  # The fifth push finds the FIFO full.
        last = await step(dut, words, last, 1, 0, data)
    for _ in range(5):
        last = await step(dut, words, last, 0, 1, 0)


@cocotb.test()
async def test_random_traffic(dut):
    await start(dut)
    words, last = deque(), 0
    for _ in range(1000):
        last = await step(dut, words, last, random.random() < 0.6, random.random() < 0.5, random.randrange(256))
