/* Unit tests for addon/nut/us3000-frame.c, the US3000 0x71 frame decoder.
 *   cc -std=c99 -Wall -Wextra -Iaddon/nut -o test_frame \
 *      addon/tests/test_frame.c addon/nut/us3000-frame.c
 *   ./test_frame addon/tests/fixtures/us3000-tb-v3.7-battery-noload.hex \
 *                addon/tests/fixtures/us3000-tb-v3.7-mains-noload.hex \
 *                addon/tests/fixtures/us3000-tb-v3.7-mains-fullpack-16v.hex \
 *                addon/tests/fixtures/us3000-tb-v3.7-mains-fullpack-16v4.hex
 * build-driver.sh runs it before building the driver.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "us3000-frame.h"

static int failures = 0;

#define CHECK(cond) do { if (!(cond)) { \
	fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); failures++; } } while (0)

/* First non-comment line of a hex fixture -> bytes. Returns the length. */
static size_t load_fixture(const char *path, unsigned char *buf, size_t max)
{
	char	line[1024];
	size_t	n = 0;
	FILE	*f = fopen(path, "r");

	if (!f) {
		perror(path);
		exit(2);
	}
	while (fgets(line, sizeof(line), f)) {
		char	*p = line, *end;

		if (line[0] == '#' || line[0] == '\n')
			continue;
		for (;;) {
			unsigned long v = strtoul(p, &end, 16);

			if (end == p || n >= max)
				break;
			buf[n++] = (unsigned char)v;
			p = end;
		}
		break;
	}
	fclose(f);
	return n;
}

static void test_sample(const unsigned char *s, size_t len)
{
	us3000_frame_t	f;

	CHECK(len == 64);
	CHECK(us3000_frame_decode(s, len, &f) == US3000_OK);
	CHECK(f.charge == 100);
	CHECK(f.pack_mv == 12992);
	CHECK(f.cell_mv[0] == 3237 && f.cell_mv[1] == 3231);
	CHECK(f.cell_mv[2] == 3235 && f.cell_mv[3] == 3234);
	CHECK(f.aux_mv == 13054);
	CHECK(f.temp_c[0] == 25 && f.temp_c[1] == 30);
	CHECK(f.in_mv == 261 && f.in2_mv == 0);		/* no input on battery */
	CHECK(f.charge_raw == 0 && f.discharge_raw == 10);
	CHECK(f.fw_major == 3 && f.fw_minor == 7 && f.fw_minor_hdr == 7);
}

static void test_mains(const unsigned char *s, size_t len)
{
	us3000_frame_t	f;

	CHECK(len == 64);
	CHECK(us3000_frame_decode(s, len, &f) == US3000_OK);
	CHECK(f.charge == 100);
	CHECK(f.pack_mv == 12825);
	CHECK(f.raw43 == 0 && f.raw44 == 100);	/* empty pack: only [44] says 100 */
	CHECK(f.cell_mv[0] == 3196 && f.cell_mv[1] == 3190);
	CHECK(f.cell_mv[2] == 3193 && f.cell_mv[3] == 3192);
	CHECK(f.in_mv == 12467 && f.in2_mv == 12405);
	CHECK(f.aux_mv == 12886);
	CHECK(f.charge_raw == 15 && f.discharge_raw == 0);
	CHECK(f.fw_major == 3 && f.fw_minor == 7);
}

/* Regression: a full pack above 16 V was rejected as implausible. */
static void test_fullpack(const unsigned char *a, size_t alen,
	const unsigned char *b, size_t blen)
{
	us3000_frame_t	f;
	unsigned char	x[64];

	CHECK(alen == 64 && blen == 64);
	CHECK(us3000_frame_decode(a, alen, &f) == US3000_OK);
	CHECK(f.charge == 100 && f.raw43 == 88 && f.raw44 == 100 && f.pack_mv == 16001);
	CHECK(f.raw20 == 860 && f.raw24 == 601 && f.raw28 == 11);
	CHECK(f.charge_raw == 168);			/* top-off charge */
	CHECK(f.cell_mv[0] == 3986 && f.cell_mv[1] == 3981);
	CHECK(f.cell_mv[2] == 3977 && f.cell_mv[3] == 3980);

	CHECK(us3000_frame_decode(b, blen, &f) == US3000_OK);
	CHECK(f.charge == 95 && f.raw43 == 98 && f.raw44 == 95 && f.pack_mv == 16357);
	CHECK(f.raw20 == 867 && f.raw24 == 580 && f.raw28 == 11 && f.discharge_raw == 10);

	/* A discharge current above 255 needs the high byte [31]. */
	memcpy(x, b, 64); x[31] = 0x01; x[32] = 0x2c;
	CHECK(us3000_frame_decode(x, 64, &f) == US3000_OK && f.discharge_raw == 300);
	CHECK(f.cell_mv[0] == 4073 && f.cell_mv[1] == 4070);
	CHECK(f.cell_mv[2] == 4068 && f.cell_mv[3] == 4068);

	/* Still rejected: a pack of 19 V (cells no longer add up either). */
	memcpy(x, b, 64); x[43] = 101;
	CHECK(us3000_frame_decode(x, 64, &f) == US3000_ERR_IMPLAUSIBLE);
	memcpy(x, b, 64); x[33] = 0x4a; x[34] = 0x38;
	CHECK(us3000_frame_decode(x, 64, &f) == US3000_ERR_IMPLAUSIBLE);
}

static void test_rejects(const unsigned char *s)
{
	unsigned char	b[64];
	us3000_frame_t	f;

	CHECK(us3000_frame_decode(s, 63, &f) == US3000_ERR_LENGTH);
	CHECK(us3000_frame_decode(NULL, 64, &f) == US3000_ERR_LENGTH);

	memcpy(b, s, 64); b[0] = 0x01;				/* standard report */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_HEADER);
	memcpy(b, s, 64); b[1] = 0x01;				/* US2000 subtype */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_HEADER);

	memcpy(b, s, 64); b[2] = 0x03; b[58] = 0x03;		/* V3.3 */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_FIRMWARE);
	CHECK(f.fw_major == 3 && f.fw_minor == 3 && f.charge == 0);
	memcpy(b, s, 64); b[2] = 0x08;				/* version copies disagree */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_FIRMWARE);

	memcpy(b, s, 64); b[44] = 101;				/* charge > 100 */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_IMPLAUSIBLE);
	memcpy(b, s, 64); b[33] = 0x00; b[34] = 0x00;		/* pack 0 V */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_IMPLAUSIBLE);
	memcpy(b, s, 64); b[33] = 0x2a; b[34] = 0xf8;		/* 11000 mV: cells don't add up */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_IMPLAUSIBLE);
	memcpy(b, s, 64); b[35] = 0x00; b[36] = 0x10;		/* cell 1 = 16 mV */
	CHECK(us3000_frame_decode(b, 64, &f) == US3000_ERR_IMPLAUSIBLE);

	/* Longer reads are fine as long as the frame is complete. */
	{
		unsigned char big[80];
		memset(big, 0, sizeof(big));
		memcpy(big, s, 64);
		CHECK(us3000_frame_decode(big, sizeof(big), &f) == US3000_OK);
	}
}

static void test_lb(const unsigned char *s)
{
	const us3000_lb_cfg_t	cfg = { 20, 12000, 2900 };
	us3000_lb_state_t	st = { 0, NULL };
	us3000_frame_t		f;

	us3000_frame_decode(s, 64, &f);

	/* Full battery: never LB, on mains or on battery. */
	CHECK(us3000_lb_decide(&st, &cfg, 0, &f) == 0);
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 0);

	/* Low charge on mains (recharging after an outage): no LB. */
	f.charge = 5;
	CHECK(us3000_lb_decide(&st, &cfg, 0, &f) == 0);

	/* On battery: LB at charge <= low, inclusive. */
	f.charge = 21;
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 0);
	f.charge = 20;
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 1);
	CHECK(st.reason && !strcmp(st.reason, "charge"));

	/* Latched while on battery, even if charge reads higher or frames stop. */
	f.charge = 25;
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 1);
	CHECK(us3000_lb_decide(&st, &cfg, 1, NULL) == 1);

	/* Back on mains clears it. */
	CHECK(us3000_lb_decide(&st, &cfg, 0, &f) == 0);
	CHECK(st.latched == 0);

	/* A missing frame alone never raises LB. */
	CHECK(us3000_lb_decide(&st, &cfg, 1, NULL) == 0);

	/* A charge byte stuck at 100 doesn't hide a flat pack. */
	us3000_frame_decode(s, 64, &f);
	f.pack_mv = 11990;
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 1);
	CHECK(!strcmp(st.reason, "pack voltage"));
	us3000_lb_decide(&st, &cfg, 0, &f);

	/* ... nor a single weak cell. */
	us3000_frame_decode(s, 64, &f);
	f.cell_mv[2] = 2890;
	CHECK(us3000_lb_decide(&st, &cfg, 1, &f) == 1);
	CHECK(!strcmp(st.reason, "cell voltage"));
	us3000_lb_decide(&st, &cfg, 0, &f);

	/* Voltage backstops can be turned off. */
	{
		const us3000_lb_cfg_t off = { 20, 0, 0 };
		us3000_frame_decode(s, 64, &f);
		f.pack_mv = 11000; f.cell_mv[0] = 2500;
		CHECK(us3000_lb_decide(&st, &off, 1, &f) == 0);
	}
}

int main(int argc, char **argv)
{
	unsigned char	s[256], m[256], p1[256], p2[256];
	size_t		len, mlen, p1len, p2len;

	if (argc != 5) {
		fprintf(stderr, "usage: %s battery.hex mains.hex fullpack-16v.hex fullpack-16v4.hex\n", argv[0]);
		return 2;
	}
	len = load_fixture(argv[1], s, sizeof(s));
	mlen = load_fixture(argv[2], m, sizeof(m));
	p1len = load_fixture(argv[3], p1, sizeof(p1));
	p2len = load_fixture(argv[4], p2, sizeof(p2));

	test_sample(s, len);
	test_mains(m, mlen);
	test_fullpack(p1, p1len, p2, p2len);
	test_rejects(s);
	test_rejects(m);
	test_lb(s);

	if (failures) {
		fprintf(stderr, "test_frame: %d failure(s)\n", failures);
		return 1;
	}
	printf("test_frame: all passed\n");
	return 0;
}
