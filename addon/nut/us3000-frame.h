/* us3000-frame.h - decoder for the UGREEN US3000's vendor input report 0x71
 *
 * The US3000 (USB 2b89:ffff, "TB" build, firmware V3.7) puts 0 in the
 * standard HID PowerSummary.RemainingCapacity, but pushes the real battery
 * state about once a second as a 64-byte input report with ID 0x71 that its
 * report descriptor does not describe. This module decodes that frame and
 * decides the low-battery state from it. It is plain C99 with no NUT
 * dependencies so it can be unit-tested on its own (addon/tests/test_frame.c).
 *
 * Copyright (C) 2026 the us3000-dsm contributors
 * GPL-2.0-or-later (it is compiled into NUT's usbhid-ups).
 */
#ifndef US3000_FRAME_H
#define US3000_FRAME_H

#include <stddef.h>

#define US3000_REPORT_ID	0x71
#define US3000_FRAME_SUBTYPE	0x03	/* [1]; the US2000 sends 0x01/0x02 */
#define US3000_FRAME_LEN	64
#define US3000_CELLS		4

/* Byte offsets, counted from the report ID at [0]. Verified against
 * V3.7 captures on battery and on mains, both without load
 * (addon/tests/fixtures/). */
#define US3000_OFF_FW_MINOR	2	/* 0x07 on V3.7, 0x03 on V3.3 */
#define US3000_OFF_IN_MV	16	/* BE u16, DC input mV: ~12.47 V on mains, ~0.26 V on battery */
#define US3000_OFF_IN2_MV	18	/* BE u16, second input-side mV: ~12.40 V on mains, 0 on battery */
#define US3000_OFF_AUX_MV	22	/* BE u16, NOT the 12 V output: pack voltage + 60..90 mV in every frame (13.05 V on battery, 12.89 V on mains, 16.4 V on a full pack) */
#define US3000_OFF_TEMP1	26	/* deg C (medium confidence) */
#define US3000_OFF_TEMP2	27	/* deg C (medium confidence) */
#define US3000_OFF_RAW20	20	/* BE u16, unidentified: 27 with no load, 860..1360 with a NAS on mains; proportional to RAW24 (about 1.43..1.49x, rising with pack voltage): an output-side current in mA? */
#define US3000_OFF_RAW24	24	/* BE u16, unidentified: 15 with no load, 580..930 with a NAS on mains: a pack-side current in mA? */
#define US3000_OFF_RAW28	28	/* unidentified: 0 with no load, 11..14 with a NAS on mains: watts? */
#define US3000_OFF_CHG_CUR	30	/* charge current, about 10 mA per unit (estimate): 15 on an empty pack, 168 at the start of a top-off charge; 0 on battery */
#define US3000_OFF_DIS_CUR	31	/* BE u16 at [31..32] (a single byte would wrap at 256), about 10 mA per unit (estimate): 10 idle, 100..250 with a DS220+ on battery; 0 on mains */
#define US3000_OFF_PACK_MV	33	/* BE u16, battery pack mV */
#define US3000_OFF_CELL_MV	35	/* 4 x BE u16, cell mV (3.2 V..4.1 V seen) */
#define US3000_OFF_RAW43	43	/* charge %, most likely: a function of the pack voltage (0 at 3.2 V/cell, 88 at 4.0, 98 at 4.07, 100 from 4.09) */
#define US3000_OFF_CHARGE	44	/* NOT a live charge: 100 with empty cells (3.2 V), 100 at 4.1 V, then 95 for hours. Default source of .charge in the decoder; the driver picks [43] */
#define US3000_OFF_FW_VER	57	/* [57]=major, [58]=minor: 03 07 on V3.7 */

typedef struct {
	unsigned	fw_major, fw_minor;	/* from [57..58] */
	unsigned	fw_minor_hdr;		/* from [2] */
	unsigned	charge;			/* % */
	unsigned	raw43, raw44;		/* [43] and [44], published as experimental.us3000.byte43/byte44 */
	unsigned	pack_mv;
	unsigned	cell_mv[US3000_CELLS];
	unsigned	aux_mv;
	unsigned	in_mv, in2_mv;
	unsigned	temp_c[2];
	unsigned	charge_raw, discharge_raw;
	unsigned	raw20, raw24, raw28;	/* unidentified, published as experimental.us3000.raw20/24/28 */
} us3000_frame_t;

enum {
	US3000_OK = 0,
	US3000_ERR_LENGTH,	/* not a full 64-byte frame */
	US3000_ERR_HEADER,	/* not 71 03 */
	US3000_ERR_FIRMWARE,	/* header fine, firmware layout not known: log, don't decode */
	US3000_ERR_IMPLAUSIBLE	/* known firmware but values fail the sanity checks */
};

/* Decodes buf (len bytes, starting with the report ID). Fills *out on
 * US3000_OK; on US3000_ERR_FIRMWARE only the fw_* fields are filled. */
int us3000_frame_decode(const unsigned char *buf, size_t len, us3000_frame_t *out);
const char *us3000_frame_strerror(int code);

/* Low-battery decision. LB is raised only on battery, and is then latched
 * until the UPS is back on mains, so a charge that bounces around the
 * threshold can't make LB flap. A missing frame (f == NULL) never raises
 * LB, but it doesn't clear a latched one either. */
typedef struct {
	unsigned	charge_low;	/* %, LB at charge <= this */
	unsigned	lb_pack_mv;	/* 0 = off; LB at pack <= this (backstop for a stuck charge byte) */
	unsigned	lb_cell_mv;	/* 0 = off; LB when any cell <= this */
} us3000_lb_cfg_t;

typedef struct {
	int		latched;
	const char	*reason;	/* static string, why LB is (or was last) set */
} us3000_lb_state_t;

int us3000_lb_decide(us3000_lb_state_t *st, const us3000_lb_cfg_t *cfg,
	int on_battery, const us3000_frame_t *f);

#endif /* US3000_FRAME_H */
