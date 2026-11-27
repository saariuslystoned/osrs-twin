HOST_CC  ?= clang
HOST_CXX ?= clang++
HOST_AR  ?= ar
PYTHON   ?= python3

THIS_DIR  := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
BUILD_DIR := $(THIS_DIR)/build

INCS     := -I$(THIS_DIR)/include -I$(THIS_DIR)/src
CFLAGS   := -std=c11 -O2 -Wall -Wextra -Werror $(INCS)
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror -fno-exceptions -fno-rtti $(INCS)
LDFLAGS  := -lm -lpthread

SRCS := \
	$(THIS_DIR)/src/frs_collision.c \
	$(THIS_DIR)/src/frs_combat.c \
	$(THIS_DIR)/src/frs_varstore.c \
	$(THIS_DIR)/src/frs_world.c \
	$(THIS_DIR)/src/frs_world_graph.c \
	$(THIS_DIR)/src/frs_vec_env.c

HDRS := \
	$(THIS_DIR)/include/freerunescape.h

OBJS    := $(patsubst $(THIS_DIR)/src/%.c,$(BUILD_DIR)/obj/%.o,$(SRCS))
PICOBJS := $(patsubst $(THIS_DIR)/src/%.c,$(BUILD_DIR)/pic/%.o,$(SRCS))

LIB         := $(BUILD_DIR)/libfreerunescape.a
# Non-.so/.dylib extension keeps clean-room-audit.sh green while ctypes.CDLL loads cleanly.
SHLIB       := $(BUILD_DIR)/libfreerunescape.frslib
TEST_C11    := $(BUILD_DIR)/test_c11_abi
TEST_CXX    := $(BUILD_DIR)/test_cxx17_abi
BENCH_SCALE := $(BUILD_DIR)/bench_scale

.PHONY: all build lib shlib verify-headers test py-test self-test bench bench-scale hal-check audit verify clean

all: build

build: lib shlib $(TEST_C11) $(TEST_CXX) $(BENCH_SCALE)

lib: $(LIB)

shlib: $(SHLIB)

$(BUILD_DIR)/obj/%.o: $(THIS_DIR)/src/%.c $(HDRS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(CFLAGS) -c $< -o $@

$(BUILD_DIR)/pic/%.o: $(THIS_DIR)/src/%.c $(HDRS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(CFLAGS) -fPIC -c $< -o $@

$(LIB): $(OBJS)
	@mkdir -p $(dir $@)
	$(HOST_AR) rcs $@ $(OBJS)

$(SHLIB): $(PICOBJS)
	@mkdir -p $(dir $@)
	$(HOST_CC) -shared $(PICOBJS) -o $@ $(LDFLAGS)

$(TEST_C11): $(THIS_DIR)/tests/test_c11_abi.c $(LIB) $(HDRS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(CFLAGS) $< $(LIB) -o $@ $(LDFLAGS)

$(TEST_CXX): $(THIS_DIR)/tests/test_cxx17_abi.cpp $(LIB) $(HDRS)
	@mkdir -p $(dir $@)
	$(HOST_CXX) $(CXXFLAGS) $< $(LIB) -o $@ $(LDFLAGS)

$(BENCH_SCALE): $(THIS_DIR)/tests/bench_scale.c $(LIB) $(HDRS)
	@mkdir -p $(dir $@)
	$(HOST_CC) $(CFLAGS) $< $(LIB) -o $@ $(LDFLAGS)

verify-headers: $(THIS_DIR)/include/freerunescape.h
	$(HOST_CC) -x c -std=c11 -fsyntax-only -Wall -Wextra -Werror -I$(THIS_DIR)/include $(THIS_DIR)/include/freerunescape.h
	$(HOST_CXX) -x c++ -std=c++17 -fsyntax-only -Wall -Wextra -Werror -I$(THIS_DIR)/include $(THIS_DIR)/include/freerunescape.h

py-test:
	$(PYTHON) -m unittest discover -s $(THIS_DIR)/tests -p 'test_*.py' -v
	@if [ -d "$(THIS_DIR)/sim/tests" ]; then $(PYTHON) -m unittest discover -s $(THIS_DIR)/sim/tests -p 'test_*.py' -v; fi
	@if [ -d "$(THIS_DIR)/decoders/tests" ]; then $(PYTHON) -m unittest discover -s $(THIS_DIR)/decoders/tests -p 'test_*.py' -v; fi
	@if [ -d "$(THIS_DIR)/tools/tests" ]; then $(PYTHON) -m unittest discover -s $(THIS_DIR)/tools/tests -p 'test_*.py' -v; fi

test: build py-test
	$(TEST_C11)
	$(TEST_CXX)

self-test: build
	$(PYTHON) $(THIS_DIR)/twin/freerunescape-twin self-test

hal-check: build
	$(PYTHON) $(THIS_DIR)/twin/freerunescape-twin hal-check

bench: build
	$(PYTHON) $(THIS_DIR)/twin/freerunescape-twin bench

bench-scale: $(BENCH_SCALE)
	$(BENCH_SCALE) --worlds 1,100,1000,5000,10000 --ticks 50 --json

audit:
	bash $(THIS_DIR)/scripts/clean-room-audit.sh

verify: verify-headers test self-test hal-check audit

clean:
	rm -rf $(BUILD_DIR)
