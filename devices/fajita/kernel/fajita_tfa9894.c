/*
 * OnePlus 6T (fajita) bottom speaker Smart PA: NXP TFA9894 on qupv3_se4_i2c.
 *
 * Verified from fajita.dts & fajita-touch-overlay06.dts & pinctrl-sdm845-v2.c:
 *   - I2C address: 0x34 (nxp,tfa9894)
 *   - I2C bus:     qupv3_se4_i2c -> GPIO 89 (SDA, SOUTH 0x03d59000), GPIO 90 (SCL, SOUTH 0x03d5a000)
 *   - Reset GPIO:  GPIO 69 (0x45, EAST 0x03545000, active-high reset: 0 = running, 1 = reset)
 *
 * Opt-in behind boot-arg fajita_audio=1. Phase 1/2: read-only I2C probe of
 * TFA9894 VERSION (reg 0x03, low byte 0x94) and STATUS (reg 0x00), restoring
 * the TLMM mux afterwards.
 */
#include <kern/clock.h>
#include <kern/thread.h>
#include <kern/thread_call.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/systm.h>

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern kern_return_t thread_terminate(thread_t thread);
extern void loader_log_line(const char *line);

#define TFA_I2C_ADDR    0x34u
#define TFA_REG_STATUS  0x00u
#define TFA_REG_VERSION 0x03u

#define TFA_RST_PA      0x03545000UL    /* GPIO 69, EAST tile */
#define TFA_SDA_PA      0x03d59000UL    /* GPIO 89, SOUTH tile */
#define TFA_SCL_PA      0x03d5a000UL    /* GPIO 90, SOUTH tile */

#define GPIO_CTL        0x00u
#define GPIO_IN_OUT     0x04u
#define GPIO_OE         (1u << 9)
#define GPIO_OUT        (1u << 1)
#define GPIO_IN         (1u << 0)

unsigned fajita_audio_stage[6];
uint16_t fajita_tfa_version;
uint16_t fajita_tfa_status;

static vm_offset_t tfa_rst_va, tfa_sda_va, tfa_scl_va;
static uint32_t tfa_sda_saved, tfa_scl_saved;

static inline uint32_t
tfa_rd(vm_offset_t va, uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(va + off);
	__asm__ volatile ("dsb sy" ::: "memory");
	return v;
}

static inline void
tfa_wr(vm_offset_t va, uint32_t off, uint32_t v)
{
	*(volatile uint32_t *)(va + off) = v;
	__asm__ volatile ("dsb sy" ::: "memory");
}

static void
tfa_spin_us(uint32_t us)
{
	uint64_t ticks, began = mach_absolute_time();
	nanoseconds_to_absolutetime((uint64_t)us * NSEC_PER_USEC, &ticks);
	while (mach_absolute_time() - began < ticks) {
		__asm__ volatile ("yield" ::: "memory");
	}
}

static void
tfa_pin_in(vm_offset_t va)
{
	tfa_wr(va, GPIO_CTL, 0x003u); /* GPIO func=0, pull-up, input */
}

static void
tfa_pin_low(vm_offset_t va)
{
	tfa_wr(va, GPIO_IN_OUT, 0u);
	tfa_wr(va, GPIO_CTL, GPIO_OE); /* GPIO func=0, output low */
}

static bool
tfa_pin_level(vm_offset_t va)
{
	return (tfa_rd(va, GPIO_IN_OUT) & GPIO_IN) != 0;
}

static bool
tfa_scl_high(void)
{
	tfa_pin_in(tfa_scl_va);
	for (unsigned i = 0; i < 200; i++) {
		if (tfa_pin_level(tfa_scl_va)) {
			tfa_spin_us(4);
			return true;
		}
		tfa_spin_us(2);
	}
	return false;
}

static void
tfa_i2c_start(void)
{
	tfa_pin_in(tfa_sda_va);
	tfa_scl_high();
	tfa_pin_low(tfa_sda_va);
	tfa_spin_us(4);
	tfa_pin_low(tfa_scl_va);
	tfa_spin_us(4);
}

static void
tfa_i2c_stop(void)
{
	tfa_pin_low(tfa_scl_va);
	tfa_pin_low(tfa_sda_va);
	tfa_spin_us(4);
	tfa_scl_high();
	tfa_pin_in(tfa_sda_va);
	tfa_spin_us(4);
}

static bool
tfa_i2c_write_byte(uint8_t byte)
{
	for (unsigned b = 0; b < 8; b++) {
		if (byte & 0x80u) {
			tfa_pin_in(tfa_sda_va);
		} else {
			tfa_pin_low(tfa_sda_va);
		}
		tfa_spin_us(3);
		if (!tfa_scl_high()) { return false; }
		tfa_pin_low(tfa_scl_va);
		tfa_spin_us(3);
		byte <<= 1;
	}
	tfa_pin_in(tfa_sda_va);
	tfa_spin_us(3);
	if (!tfa_scl_high()) { return false; }
	bool ack = !tfa_pin_level(tfa_sda_va);
	tfa_pin_low(tfa_scl_va);
	tfa_spin_us(3);
	return ack;
}

static bool
tfa_i2c_read_byte(uint8_t *out, bool send_ack)
{
	uint8_t v = 0;
	tfa_pin_in(tfa_sda_va);
	for (unsigned b = 0; b < 8; b++) {
		tfa_spin_us(3);
		if (!tfa_scl_high()) { return false; }
		v = (uint8_t)((v << 1) | (tfa_pin_level(tfa_sda_va) ? 1u : 0u));
		tfa_pin_low(tfa_scl_va);
		tfa_spin_us(3);
	}
	if (send_ack) {
		tfa_pin_low(tfa_sda_va);
	} else {
		tfa_pin_in(tfa_sda_va);
	}
	tfa_spin_us(3);
	if (!tfa_scl_high()) { return false; }
	tfa_pin_low(tfa_scl_va);
	tfa_pin_in(tfa_sda_va);
	tfa_spin_us(3);
	*out = v;
	return true;
}

static bool
tfa_read_reg16(uint8_t reg, uint16_t *out)
{
	uint8_t hi = 0, lo = 0;
	tfa_i2c_start();
	if (!tfa_i2c_write_byte((uint8_t)(TFA_I2C_ADDR << 1))) {
		tfa_i2c_stop();
		return false;
	}
	if (!tfa_i2c_write_byte(reg)) {
		tfa_i2c_stop();
		return false;
	}
	tfa_i2c_start();
	if (!tfa_i2c_write_byte((uint8_t)((TFA_I2C_ADDR << 1) | 1u))) {
		tfa_i2c_stop();
		return false;
	}
	if (!tfa_i2c_read_byte(&hi, true) || !tfa_i2c_read_byte(&lo, false)) {
		tfa_i2c_stop();
		return false;
	}
	tfa_i2c_stop();
	*out = (uint16_t)(((uint16_t)hi << 8) | lo);
	return true;
}

static void
fajita_tfa9894_thread(__unused void *param, __unused wait_result_t wr)
{
	delay_for_interval(6000, NSEC_PER_MSEC);
	fajita_audio_stage[0] = 2;

	tfa_rst_va = ml_io_map(TFA_RST_PA, 0x1000);
	tfa_sda_va = ml_io_map(TFA_SDA_PA, 0x1000);
	tfa_scl_va = ml_io_map(TFA_SCL_PA, 0x1000);
	if (!tfa_rst_va || !tfa_sda_va || !tfa_scl_va) {
		fajita_audio_stage[0] = 3;
		thread_terminate(current_thread());
		return;
	}

	tfa_sda_saved = tfa_rd(tfa_sda_va, GPIO_CTL);
	tfa_scl_saved = tfa_rd(tfa_scl_va, GPIO_CTL);
	tfa_pin_in(tfa_sda_va);
	tfa_pin_in(tfa_scl_va);
	tfa_spin_us(10);

	bool idle = tfa_pin_level(tfa_sda_va) && tfa_pin_level(tfa_scl_va);
	fajita_audio_stage[1] = idle ? 2 : 3;

	uint16_t ver = 0, st = 0;
	bool ok = tfa_read_reg16(TFA_REG_VERSION, &ver);
	if (!ok) {
		/* Ensure reset-gpio (active high) is de-asserted (low) and retry once. */
		tfa_pin_low(tfa_rst_va);
		delay_for_interval(5, NSEC_PER_MSEC);
		ok = tfa_read_reg16(TFA_REG_VERSION, &ver);
	}
	fajita_audio_stage[2] = ok ? 2 : 3;
	if (ok) {
		fajita_tfa_version = ver;
		tfa_read_reg16(TFA_REG_STATUS, &st);
		fajita_tfa_status = st;
		fajita_audio_stage[3] = ((ver & 0x00ffu) == 0x94u) ? 2 : 3;
		printf("fajita-audio: TFA9894@0x34 version=%#04x status=%#04x\n", ver, st);
	} else {
		printf("fajita-audio: TFA9894@0x34 probe NACK (bus_idle=%d)\n", idle);
	}

	tfa_wr(tfa_sda_va, GPIO_CTL, tfa_sda_saved);
	tfa_wr(tfa_scl_va, GPIO_CTL, tfa_scl_saved);
	thread_terminate(current_thread());
}

void
fajita_tfa9894_init(void)
{
	uint32_t enabled = 0;
	thread_t thread;

	if (!PE_parse_boot_argn("fajita_audio", &enabled, sizeof(enabled)) || enabled == 0) {
		return;
	}
	fajita_audio_stage[0] = 1;
	if (kernel_thread_start(fajita_tfa9894_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}
