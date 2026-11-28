// SPDX-FileCopyrightText: 2026 Thalovant
// SPDX-License-Identifier: Apache-2.0
/* Runs the faceplate firmware on a simulated ATmega328P (simavr) and talks to it as the Pi and a hand would.
 *
 *   faceplate_sim firmware.elf < script
 *
 * Script lines, one at a time, in simulated time:
 *   wait MS            let the chip run
 *   send TEXT          put TEXT and a newline on the serial line, a byte per byte time at the current rate
 *   raw TEXT           the same without the newline
 *   rate BAUD          the byte time used from now on (the simulator has no wrong-rate noise)
 *   press | release    the knob's button (PD2, active low)
 *   eyes               print how many times the eye ring has been redrawn since the last `eyes`
 *   baud               print the rate the chip's serial port is set to
 *   heap BRKVAL START  where the heap's end is kept and where the heap starts (hex, from the build's symbols)
 *   memory             print the least room there has been between the heap and the stack since the last `memory`
 *   lit                print how many of the 24 eye LEDs were lit at the last drawing
 *   mouth              print the mouth's memory: what the display driver (HT1632: CS PD7, WR PB0, DATA PB1) holds
 * Output: "<ms> < line" for every line the chip prints, and the answers to `eyes`.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <simavr/sim_avr.h>
#include <simavr/sim_elf.h>
#include <simavr/avr_uart.h>
#include <simavr/avr_ioport.h>

#define F_CPU 16000000UL
#define PIXELS 24
static avr_t *avr;
static char line[256];
static size_t length;
static unsigned long long eye_edges;
static int xon = 1;

static double now_ms(void) { return (double)avr->cycle * 1000.0 / F_CPU; }

static void uart_out(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq; (void)param;
    if (value == '\n') {
        while (length && line[length - 1] == '\r') length--;
        line[length] = 0;
        printf("%.1f < %s\n", now_ms(), line);
        length = 0;
    } else if (length < sizeof(line) - 1) {
        line[length++] = (char)value;
    }
}
static void uart_xon(struct avr_irq_t *irq, uint32_t value, void *param) { (void)irq; (void)value; (void)param; xon = 1; }
static void uart_xoff(struct avr_irq_t *irq, uint32_t value, void *param) { (void)irq; (void)value; (void)param; xon = 0; }
/* The eyes' LEDs hear a bit as a pulse: long for a one. Twenty-four bits an LED; a pause ends a drawing. */
static avr_cycle_count_t eye_rose = 0, eye_fell = 0;
static int eye_bit = 0, eye_lit = 0, eye_drawing_lit = 0, eye_led_on = 0;
static void eye_pin(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq; (void)param;
    if (value) {
        if (avr->cycle - eye_fell > 640) { eye_bit = 0; eye_drawing_lit = 0; eye_led_on = 0; }   /* 40 us: a new drawing */
        if (!eye_rose) eye_edges++;
        eye_rose = avr->cycle ? avr->cycle : 1;
    } else if (eye_rose) {
        if (avr->cycle - eye_rose > 9) eye_led_on = 1;       /* longer than 0.56 us */
        eye_rose = 0; eye_fell = avr->cycle;
        if (++eye_bit % 24 == 0) { eye_drawing_lit += eye_led_on; eye_led_on = 0; if (eye_bit == 24 * 24) eye_lit = eye_drawing_lit; }
    }
}

/* What a hand holds a pin at: kept through the chip's own writes to the port (its pull-up would win otherwise) and
 * through a restart of the chip (which makes the simulator forget it). */
static int knob_level = 1;
static void hold_pin(int level) {
    avr_ioport_external_t external = { .name = 'D', .mask = 1 << 2, .value = level ? (1 << 2) : 0 };
    avr_ioctl(avr, AVR_IOCTL_IOPORT_SET_EXTERNAL('D'), &external);
    avr_irq_t *pin = avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('D'), 2);
    if (!!(avr->data[0x29] & (1 << 2)) != level) {          /* PIND disagrees: say it again, as a change */
        avr_raise_irq(pin, !level);
    }
    avr_raise_irq(pin, level);
    knob_level = level;
}

/* The mouth's driver, as it hears the chip: bits clocked in on WR while CS is low. A write is 101, seven bits of
 * address, then four bits for each address from there on. */
static uint8_t mouth_memory[128], selected = 0, write_data = 0, clock_level = 1;
static uint8_t bits[600];
static int nbits = 0;

static void mouth_cs(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq; (void)param;
    if (!value && !selected) { selected = 1; nbits = 0; }
    else if (value && selected) {
        selected = 0;
        if (nbits >= 14 && bits[0] == 1 && bits[1] == 0 && bits[2] == 1) {
            unsigned address = 0;
            for (int i = 3; i < 10; i++) address = address * 2 + bits[i];
            for (int i = 10; i + 4 <= nbits; i += 4, address++)
                mouth_memory[address & 127] = bits[i] * 8 + bits[i + 1] * 4 + bits[i + 2] * 2 + bits[i + 3];
        }
    }
}
static void mouth_wr(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq; (void)param;
    if (value && !clock_level && selected && nbits < (int)sizeof(bits)) bits[nbits++] = write_data;
    clock_level = !!value;
}
static void mouth_data(struct avr_irq_t *irq, uint32_t value, void *param) { (void)irq; (void)param; write_data = !!value; }

/* The chip has 2 KB for everything: the heap grows up towards the stack, and where they meet memory is overwritten. */
static unsigned heap_end_at = 0, heap_start = 0;
static int least_room = 100000;

static void watch_memory(void) {
    unsigned end = avr->data[heap_end_at] | (avr->data[heap_end_at + 1] << 8);
    unsigned stack = avr->data[0x5D] | (avr->data[0x5E] << 8);
    if (!end) end = heap_start;
    if (stack < 0x100 || end < heap_start || end > 0x8FF) return;          /* not set up yet */
    int room = (int)stack + 1 - (int)end;
    if (room < least_room) least_room = room;
}

static void run_ms(double ms) {
    avr_cycle_count_t end = avr->cycle + (avr_cycle_count_t)(ms * F_CPU / 1000.0);
    avr_cycle_count_t held_at = 0;
    while (avr->cycle < end) {
        if (avr->cycle - held_at > F_CPU / 100) { hold_pin(knob_level); held_at = avr->cycle; }
        int state = avr_run(avr);
        if (heap_start) watch_memory();
        if (state == cpu_Done || state == cpu_Crashed) { printf("%.1f ! the chip stopped (state %d)\n", now_ms(), state); exit(1); }
    }
}

int main(int argc, char **argv) {
    if (argc != 2) { fprintf(stderr, "usage: faceplate_sim firmware.elf < script\n"); return 2; }
    elf_firmware_t firmware;
    memset(&firmware, 0, sizeof(firmware));
    if (elf_read_firmware(argv[1], &firmware)) { fprintf(stderr, "cannot read %s\n", argv[1]); return 2; }
    avr = avr_make_mcu_by_name("atmega328p");
    avr_init(avr);
    firmware.frequency = F_CPU;
    avr_load_firmware(avr, &firmware);

    uint32_t flags = 0;
    avr_ioctl(avr, AVR_IOCTL_UART_GET_FLAGS('0'), &flags);
    flags &= ~AVR_UART_FLAG_STDIO;
    avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &flags);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUTPUT), uart_out, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUT_XON), uart_xon, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUT_XOFF), uart_xoff, NULL);
    avr_irq_t *input = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_INPUT);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('D'), 3), eye_pin, NULL);
    hold_pin(1);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('D'), 7), mouth_cs, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('B'), 0), mouth_wr, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('B'), 1), mouth_data, NULL);
    /* the encoder's two pins rest high */
    avr_raise_irq(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('C'), 0), 1);
    avr_raise_irq(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('C'), 1), 1);

    char command[1024];
    double byte_ms = 10.0 * 1000.0 / 9600.0;
    while (fgets(command, sizeof(command), stdin)) {
        command[strcspn(command, "\n")] = 0;
        if (!strncmp(command, "wait ", 5)) {
            run_ms(atof(command + 5));
        } else if (!strncmp(command, "send ", 5) || !strncmp(command, "raw ", 4)) {
            int newline = command[0] == 's';
            const char *text = command + (newline ? 5 : 4);
            printf("%.1f > %s\n", now_ms(), text);
            for (const char *p = text; ; p++) {
                int last = !*p;
                if (last && !newline) break;
                int guard = 0;
                while (!xon && guard++ < 2000) run_ms(0.05);
                avr_raise_irq(input, last ? '\n' : (uint8_t)*p);
                run_ms(byte_ms);
                if (last) break;
            }
        } else if (!strncmp(command, "rate ", 5)) {
            byte_ms = 10.0 * 1000.0 / atof(command + 5);
        } else if (!strcmp(command, "press")) {
            printf("%.1f > (button down)\n", now_ms()); hold_pin(0);
        } else if (!strcmp(command, "release")) {
            printf("%.1f > (button up)\n", now_ms()); hold_pin(1);
        } else if (!strcmp(command, "eyes")) {
            printf("%.1f = eye redraws: %.0f\n", now_ms(), (double)eye_edges / (PIXELS * 24)); eye_edges = 0;
        } else if (!strncmp(command, "heap ", 5)) {
            unsigned long end = 0, start = 0;
            if (sscanf(command + 5, "%lx %lx", &end, &start) != 2) { fprintf(stderr, "heap BRKVAL START\n"); return 2; }
            heap_end_at = end & 0xFFFF; heap_start = start & 0xFFFF; least_room = 100000;
        } else if (!strcmp(command, "memory")) {
            printf("%.1f = memory: %d\n", now_ms(), least_room); least_room = 100000;
        } else if (!strcmp(command, "lit")) {
            printf("%.1f = lit: %d\n", now_ms(), eye_lit);
        } else if (!strcmp(command, "mouth")) {
            printf("%.1f = mouth: ", now_ms());
            for (int i = 0; i < 64; i++) printf("%x", mouth_memory[i]);
            printf("\n");
        } else if (!strcmp(command, "baud")) {
            /* UBRR0 (0xC4, 0xC5) and the double speed bit of UCSR0A (0xC0) */
            unsigned ubrr = avr->data[0xC4] | (avr->data[0xC5] << 8);
            unsigned divisor = (avr->data[0xC0] & 2) ? 8 : 16;
            printf("%.1f = baud: %.0f\n", now_ms(), (double)F_CPU / (divisor * (ubrr + 1.0)));
        } else if (*command && *command != '#') {
            fprintf(stderr, "unknown command: %s\n", command); return 2;
        }
        fflush(stdout);
    }
    return 0;
}
