// SPDX-License-Identifier: MIT
/* Host test of LinkRetrain.c against a simulated root port whose link can come back at any width, and a
   simulated GPU_RST# pin. Gap filled: QEMU models neither link training nor the FCH GPIO block.
   Build and run: gcc -O1 -Wall -Werror -o /tmp/lrt src/linkretrain_host_test.c && /tmp/lrt */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t UINT8; typedef uint16_t UINT16; typedef uint32_t UINT32; typedef uint64_t UINTN;
typedef unsigned char BOOLEAN; typedef void VOID;
#define TRUE 1
#define FALSE 0
#define STATIC static
#define CONST const
#include "LinkRetrainPkg/LinkRetrainDxe/LinkRetrain.c"

static uint8_t cfg[256], iomux;
static uint32_t gpio, gpio0;
static int script[8], step, writes, ld, pending = -1, dllla_cap, dllla_broken, stale_w, gpio_writes, gpio_reads, pulses;
static uint64_t now, up_at, low_since;

static void set_sta(int width, int training) {
  /* stale_w: a down link still reads that width in NLW, as the laptop's 03.1 does (author's logs) */
  uint16_t sta = (uint16_t)(width ? (3 | width << 4) : stale_w ? (3 | stale_w << 4) : 0);
  if (training) sta |= LNKSTA_LT;
  if (width && dllla_cap && !dllla_broken) sta |= LNKSTA_DLLLA;
  memcpy(cfg + 0x52, &sta, 2);
}
static void tick(void) {            /* the link comes back up 5 ms after Link Disable is cleared */
  if (pending >= 0 && now >= up_at) { set_sta(pending, 0); pending = -1; }
}
static UINT16 r16(UINT8 r) { UINT16 v; tick(); memcpy(&v, cfg + r, 2); return v; }
static UINT32 r32(UINT8 r) { UINT32 v; tick(); memcpy(&v, cfg + r, 4); return v; }
static VOID w16(UINT8 r, UINT16 v) {
  writes++;
  assert(r == 0x50 && !(v & LNKCTL_RL));
  memcpy(cfg + r, &v, 2);
  if (v & LNKCTL_LD) { ld = 1; pending = -1; set_sta(0, 0); return; }
  if (ld) {                         /* leaving Disabled: back through Detect, width from the script */
    ld = 0;
    assert(gpio == gpio0);           /* never trains against a GPU the driver holds in reset */
    int w = script[step++];
    if (w) { pending = w; up_at = now + 5000; set_sta(0, 1); } else set_sta(0, !dllla_cap);
  }
}
static VOID stall(UINTN us) { now += us; }
static UINT8 iomux_rd(VOID) { return iomux; }
static UINT32 gpio_rd(VOID) { gpio_reads++; return gpio; }
static VOID gpio_wr(UINT32 v) {
  gpio_writes++;
  assert(ld);                       /* the pin only moves while the link is disabled */
  assert(!(v & LR_GPIO_W1C));       /* never clears pending interrupt or wake status */
  assert((v & ~LR_GPIO_OUT) == (gpio0 & ~(LR_GPIO_OUT | LR_GPIO_W1C)));  /* only the output value bit changes */
  if (!(v & LR_GPIO_OUT)) low_since = now;
  else { assert(now - low_since >= LR_PERST_US); pulses++; }
  gpio = v | (gpio & LR_GPIO_W1C);   /* W1C bits: writing 0 keeps them */
}
static const LINK_RETRAIN_HAL hal = { r16, r32, w16, stall, iomux_rd, gpio_rd, gpio_wr };

static LINK_RETRAIN_STATUS run(int vendor_ok, int port_type, int width, int dllla, const int *s, int n) {
  memset(cfg, 0, sizeof cfg); memset(script, 0, sizeof script);
  memcpy(script, s, n * sizeof *s);
  step = writes = ld = gpio_writes = gpio_reads = pulses = 0; pending = -1; now = 0; dllla_cap = dllla;
  gpio = gpio0;
  uint16_t vid = vendor_ok ? 0x1022 : 0xFFFF; memcpy(cfg, &vid, 2);
  cfg[0x34] = 0x40; cfg[0x40] = 0x10; cfg[0x41] = 0;
  uint16_t caps = (uint16_t)(2 | port_type << 4); memcpy(cfg + 0x42, &caps, 2);
  uint32_t lnkcap = 3 | 16 << 4 | (dllla ? 1u << 20 : 0); memcpy(cfg + 0x4C, &lnkcap, 4);
  set_sta(width, 0);
  LINK_RETRAIN_STATUS st;
  LinkRetrainRun(&hal, &st);
  uint16_t ctl; memcpy(&ctl, cfg + 0x50, 2);
  assert(!(ctl & LNKCTL_LD));        /* never leaves the link disabled */
  assert(gpio == gpio0);             /* the pin always ends as it was found */
  assert(now <= (uint64_t)LR_ATTEMPTS * (LR_DISABLE_US + LR_PERST_US + LR_PERST_EXIT_US + LR_LINKUP_US + LR_SETTLE_US));
  assert(writes == 2 * st.Attempts);
  assert(gpio_writes == (st.GpuReset ? 2 * st.Attempts : 0) && pulses == (st.GpuReset ? st.Attempts : 0));
  if (st.Result != LrFixed && st.Result != LrStillNarrow && st.Result != LrLinkDown) assert(gpio_reads == 0);
  return st;
}

#define CHECK(st, res, att, before, after) do { \
  assert((st).Version == 3 && (st).Result == (res) && (st).Attempts == (att)); \
  assert((st).WidthBefore == (before) && (st).WidthAfter == (after)); } while (0)

static int scenarios;

static void link_cases(int reset_expected) {
  int fix[] = {16}, narrow[] = {1, 1, 1}, dead[] = {0, 0, 0}, second[] = {1, 16}, third[] = {0, 8, 16};
  LINK_RETRAIN_STATUS st;
  for (int p = 0; p < 3; p++) {      /* DLLLA reporting; none; DLLLA reporting with a stale x16 width when down */
    int d = p != 1; stale_w = p == 2 ? 16 : 0;
    st = run(1, 4, 16, d, fix, 1);    CHECK(st, LrFullWidth, 0, 16, 16); assert(st.MaxWidth == 16 && st.SpeedBefore == 3);
    st = run(1, 4, 1, d, fix, 1);     CHECK(st, LrFixed, 1, 1, 16); assert(st.SpeedAfter == 3 && st.GpuReset == reset_expected);
    st = run(1, 4, 1, d, second, 2);  CHECK(st, LrFixed, 2, 1, 16);
    st = run(1, 4, 8, d, third, 3);   CHECK(st, LrFixed, 3, 8, 16);
    st = run(1, 4, 1, d, narrow, 3);  CHECK(st, LrStillNarrow, 3, 1, 1);
    st = run(1, 4, 1, d, dead, 3);    CHECK(st, LrLinkDown, 3, 1, 0); assert(st.SpeedAfter == 0);
    st = run(1, 4, 0, d, fix, 1);     CHECK(st, LrFixed, 1, 0, 16); assert(st.SpeedBefore == 0);
    scenarios += 7;
  }
  stale_w = 0;
  dllla_broken = 1;                  /* claims DLLLA reporting, never sets it: trusted, so read as down */
  st = run(1, 4, 16, 1, fix, 1);      CHECK(st, LrLinkDown, 3, 0, 0);
  dllla_broken = 0;
  st = run(0, 4, 16, 1, fix, 1);      CHECK(st, LrPortAbsent, 0, 0, 0);
  st = run(1, 0, 16, 1, fix, 1);      CHECK(st, LrNotRootPort, 0, 0, 0);
  st = run(1, 6, 1, 1, fix, 1);       CHECK(st, LrNotRootPort, 0, 0, 0);   /* downstream switch port: left alone */
  scenarios += 4;
}

int main(void) {
  /* The pin as the CPM table leaves it: function 1, output enabled, driven high, plus unrelated bits kept. */
  iomux = 1; gpio0 = LR_GPIO_OE | LR_GPIO_OUT | 0x00140000 | 1u << 28;  /* + a pending interrupt status */ link_cases(1);
  /* Any mismatch: Link Disable only, pin untouched. */
  iomux = 0; link_cases(0);                                        /* other IOMUX function */
  iomux = 1; gpio0 = LR_GPIO_OE;               link_cases(0);       /* driven low already */
  gpio0 = LR_GPIO_OUT;                         link_cases(0);       /* not an output */
  gpio0 = 0xFFFFFFFF;                          link_cases(0);       /* nothing there (no FCH, as in QEMU) */
  /* Reboot decision: a missing GPU reboots at most LR_MAX_REBOOTS times in a row, then the run ends. */
  for (int r = 0; r <= 5; r++) {
    UINT8 c = 0; int reboots = 0;
    while (LinkRetrainNeedReboot((UINT8)r, &c)) { reboots++; assert(c == reboots && reboots <= LR_MAX_REBOOTS); }
    assert(c == 0);                                   /* the boot that gives up, or a good boot, clears it */
    assert(reboots == ((r == LrPortAbsent || r == LrLinkDown) ? LR_MAX_REBOOTS : 0));
    scenarios++;
  }
  { UINT8 c = 1; assert(!LinkRetrainNeedReboot(LrFixed, &c) && c == 0); }      /* GPU back: counter cleared */
  { UINT8 c = 200; assert(!LinkRetrainNeedReboot(LrPortAbsent, &c) && c == 0); } /* garbage counter: no reboot */
  scenarios += 2;
  printf("linkretrain host test: %d scenarios OK\n", scenarios);
  return 0;
}
