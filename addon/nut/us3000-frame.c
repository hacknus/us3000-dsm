/* us3000-frame.c - decoder for the UGREEN US3000's vendor input report 0x71
 * See us3000-frame.h. GPL-2.0-or-later.
 */
#include "us3000-frame.h"

#include <string.h>

/* Sanity bounds. The firmware gate is the primary check; these catch a frame
 * that passes it but doesn't carry the layout we expect, so a misdecode is
 * dropped instead of published. Four cells of unknown chemistry: the pack
 * has been seen at 3.2 V and at 4.1 V per cell (16.5 V pack) while charging,
 * so the bounds cover everything up to a 4.5 V cell. Don't tighten them
 * to a chemistry's limits: a full battery would then be rejected as noise. */
#define PACK_MV_MIN	8000
#define PACK_MV_MAX	18500
#define CELL_MV_MIN	2000
#define CELL_MV_MAX	4600
#define CELL_SUM_TOLERANCE_MV	800	/* sample: 12937 summed vs 12992 pack */

static unsigned be16(const unsigned char *p)
{
	return ((unsigned)p[0] << 8) | p[1];
}

int us3000_frame_decode(const unsigned char *buf, size_t len, us3000_frame_t *out)
{
	unsigned	sum = 0;
	int		i;
	long		diff;

	memset(out, 0, sizeof(*out));

	if (!buf || len < US3000_FRAME_LEN)
		return US3000_ERR_LENGTH;
	if (buf[0] != US3000_REPORT_ID || buf[1] != US3000_FRAME_SUBTYPE)
		return US3000_ERR_HEADER;

	out->fw_minor_hdr = buf[US3000_OFF_FW_MINOR];
	out->fw_major = buf[US3000_OFF_FW_VER];
	out->fw_minor = buf[US3000_OFF_FW_VER + 1];

	/* Only V3.7 has been mapped. Both version copies must agree. */
	if (out->fw_major != 3 || out->fw_minor != 7 || out->fw_minor_hdr != 7)
		return US3000_ERR_FIRMWARE;

	out->charge = buf[US3000_OFF_CHARGE];
	out->raw43 = buf[US3000_OFF_RAW43];
	out->raw44 = buf[US3000_OFF_CHARGE];
	out->pack_mv = be16(buf + US3000_OFF_PACK_MV);
	for (i = 0; i < US3000_CELLS; i++) {
		out->cell_mv[i] = be16(buf + US3000_OFF_CELL_MV + 2 * i);
		sum += out->cell_mv[i];
	}
	out->aux_mv = be16(buf + US3000_OFF_AUX_MV);
	out->temp_c[0] = buf[US3000_OFF_TEMP1];
	out->temp_c[1] = buf[US3000_OFF_TEMP2];
	out->in_mv = be16(buf + US3000_OFF_IN_MV);
	out->in2_mv = be16(buf + US3000_OFF_IN2_MV);
	out->charge_raw = buf[US3000_OFF_CHG_CUR];
	out->discharge_raw = be16(buf + US3000_OFF_DIS_CUR);
	out->raw20 = be16(buf + US3000_OFF_RAW20);
	out->raw24 = be16(buf + US3000_OFF_RAW24);
	out->raw28 = buf[US3000_OFF_RAW28];

	if (out->charge > 100 || out->raw43 > 100
	 || out->pack_mv < PACK_MV_MIN || out->pack_mv > PACK_MV_MAX)
		return US3000_ERR_IMPLAUSIBLE;
	for (i = 0; i < US3000_CELLS; i++) {
		if (out->cell_mv[i] < CELL_MV_MIN || out->cell_mv[i] > CELL_MV_MAX)
			return US3000_ERR_IMPLAUSIBLE;
	}
	/* The cells must add up to the pack: the strongest layout check. */
	diff = (long)sum - (long)out->pack_mv;
	if (diff < -CELL_SUM_TOLERANCE_MV || diff > CELL_SUM_TOLERANCE_MV)
		return US3000_ERR_IMPLAUSIBLE;

	return US3000_OK;
}

const char *us3000_frame_strerror(int code)
{
	switch (code) {
	case US3000_OK:			return "ok";
	case US3000_ERR_LENGTH:		return "short frame";
	case US3000_ERR_HEADER:		return "not a 71 03 frame";
	case US3000_ERR_FIRMWARE:	return "unknown firmware layout";
	case US3000_ERR_IMPLAUSIBLE:	return "implausible values";
	default:			return "unknown error";
	}
}

int us3000_lb_decide(us3000_lb_state_t *st, const us3000_lb_cfg_t *cfg,
	int on_battery, const us3000_frame_t *f)
{
	int	i;

	if (!on_battery) {
		st->latched = 0;
		st->reason = NULL;
		return 0;
	}
	if (st->latched)
		return 1;
	if (!f)
		return 0;	/* no data is not a low battery; never cause safe mode */

	if (f->charge <= cfg->charge_low) {
		st->reason = "charge";
	} else if (cfg->lb_pack_mv && f->pack_mv <= cfg->lb_pack_mv) {
		st->reason = "pack voltage";
	} else {
		for (i = 0; i < US3000_CELLS; i++) {
			if (cfg->lb_cell_mv && f->cell_mv[i] <= cfg->lb_cell_mv) {
				st->reason = "cell voltage";
				break;
			}
		}
		if (i == US3000_CELLS)
			return 0;
	}
	st->latched = 1;
	return 1;
}
