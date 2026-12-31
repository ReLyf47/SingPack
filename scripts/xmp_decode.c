/* Minimal static tracker/module audio decoder & prober built on libxmp.
 *
 * Usage:
 *   xmp-decode --probe <input>
 *   xmp-decode <input> <output.wav> [max_seconds]
 *
 * Decodes 60+ tracker/module formats (MOD, XM, IT, S3M, MED, STM, 669, MTM,
 * FAR, ULT, OKT, PTM, PSM, IMF, GDM, DMF, AMF, AMS, DBM, DIGI, DSM, J2B,
 * MDL, MT2, PLM, UMX, MO3, SFX, STK, WOW, ...) to 48 kHz 16-bit stereo WAV.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <xmp.h>

#define SAMPLE_RATE 48000
#define CHANNELS 2
#define BITS_PER_SAMPLE 16
#define DEFAULT_MAX_SECONDS 1200

static void write_u16_le(FILE *f, uint16_t v) {
    unsigned char b[2] = { (unsigned char)(v & 0xff), (unsigned char)((v >> 8) & 0xff) };
    fwrite(b, 1, 2, f);
}

static void write_u32_le(FILE *f, uint32_t v) {
    unsigned char b[4] = {
        (unsigned char)(v & 0xff),
        (unsigned char)((v >> 8) & 0xff),
        (unsigned char)((v >> 16) & 0xff),
        (unsigned char)((v >> 24) & 0xff),
    };
    fwrite(b, 1, 4, f);
}

static void print_json_escaped(const char *s) {
    putchar('"');
    for (; s && *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') {
            putchar('\\');
            putchar(c);
        } else if (c < 0x20) {
            printf("\\u%04x", c);
        } else {
            putchar(c);
        }
    }
    putchar('"');
}

static int write_wav_header(FILE *f, uint32_t data_bytes) {
    uint32_t byte_rate = SAMPLE_RATE * CHANNELS * (BITS_PER_SAMPLE / 8);
    uint16_t block_align = CHANNELS * (BITS_PER_SAMPLE / 8);
    if (fseek(f, 0, SEEK_SET) != 0) return -1;
    fwrite("RIFF", 1, 4, f);
    write_u32_le(f, 36 + data_bytes);
    fwrite("WAVEfmt ", 1, 8, f);
    write_u32_le(f, 16);
    write_u16_le(f, 1); /* PCM */
    write_u16_le(f, CHANNELS);
    write_u32_le(f, SAMPLE_RATE);
    write_u32_le(f, byte_rate);
    write_u16_le(f, block_align);
    write_u16_le(f, BITS_PER_SAMPLE);
    fwrite("data", 1, 4, f);
    write_u32_le(f, data_bytes);
    return ferror(f) ? -1 : 0;
}

int main(int argc, char **argv) {
    int probe_only = 0;
    const char *in_path = NULL;
    const char *out_path = NULL;
    int max_seconds = DEFAULT_MAX_SECONDS;

    if (argc == 3 && strcmp(argv[1], "--probe") == 0) {
        probe_only = 1;
        in_path = argv[2];
    } else if (argc >= 3 && argc <= 4) {
        in_path = argv[1];
        out_path = argv[2];
        if (argc == 4) {
            int parsed = atoi(argv[3]);
            if (parsed > 0 && parsed <= 7200) max_seconds = parsed;
        }
    } else {
        fprintf(stderr, "Usage: %s [--probe] <input> [output.wav [max_seconds]]\n", argv[0]);
        return 2;
    }

    xmp_context ctx = xmp_create_context();
    if (!ctx) {
        fprintf(stderr, "xmp-decode: failed to create context\n");
        return 1;
    }

    int err = xmp_load_module(ctx, in_path);
    if (err != 0) {
        fprintf(stderr, "xmp-decode: cannot load module (%d)\n", err);
        xmp_free_context(ctx);
        return 1;
    }

    struct xmp_module_info mi;
    xmp_get_module_info(ctx, &mi);

    if (probe_only) {
        double dur = mi.seq_data ? (mi.seq_data[0].duration / 1000.0) : 0.0;
        printf("{\"title\":");
        print_json_escaped(mi.mod ? mi.mod->name : "");
        printf(",\"format\":");
        print_json_escaped(mi.mod ? mi.mod->type : "");
        printf(",\"duration\":%.3f}\n", dur);
        xmp_release_module(ctx);
        xmp_free_context(ctx);
        return 0;
    }

    if (xmp_start_player(ctx, SAMPLE_RATE, 0) != 0) {
        fprintf(stderr, "xmp-decode: failed to start player\n");
        xmp_release_module(ctx);
        xmp_free_context(ctx);
        return 1;
    }
    xmp_set_player(ctx, XMP_PLAYER_INTERP, XMP_INTERP_SPLINE);
    xmp_set_player(ctx, XMP_PLAYER_DSP, XMP_DSP_LOWPASS);

    FILE *out = fopen(out_path, "wb");
    if (!out) {
        fprintf(stderr, "xmp-decode: cannot open output %s\n", out_path);
        xmp_end_player(ctx);
        xmp_release_module(ctx);
        xmp_free_context(ctx);
        return 1;
    }

    if (write_wav_header(out, 0) != 0) {
        fclose(out);
        xmp_end_player(ctx);
        xmp_release_module(ctx);
        xmp_free_context(ctx);
        return 1;
    }

    uint64_t max_bytes = (uint64_t)max_seconds * SAMPLE_RATE * CHANNELS * (BITS_PER_SAMPLE / 8);
    if (max_bytes > 0x7fffffffU) max_bytes = 0x7fffffffU;
    uint64_t written = 0;

    struct xmp_frame_info fi;
    while (xmp_play_frame(ctx) == 0) {
        xmp_get_frame_info(ctx, &fi);
        if (fi.loop_count > 0) break;
        if (fi.buffer && fi.buffer_size > 0) {
            uint64_t chunk = (uint64_t)fi.buffer_size;
            if (written + chunk > max_bytes) {
                chunk = max_bytes - written;
                chunk -= chunk % (CHANNELS * (BITS_PER_SAMPLE / 8));
            }
            if (chunk > 0) {
                if (fwrite(fi.buffer, 1, (size_t)chunk, out) != (size_t)chunk) {
                    fprintf(stderr, "xmp-decode: write failed\n");
                    fclose(out);
                    xmp_end_player(ctx);
                    xmp_release_module(ctx);
                    xmp_free_context(ctx);
                    return 1;
                }
                written += chunk;
            }
            if (written >= max_bytes) break;
        }
    }

    if (written == 0 || write_wav_header(out, (uint32_t)written) != 0) {
        fprintf(stderr, "xmp-decode: produced no audio\n");
        fclose(out);
        xmp_end_player(ctx);
        xmp_release_module(ctx);
        xmp_free_context(ctx);
        return 1;
    }

    fclose(out);
    xmp_end_player(ctx);
    xmp_release_module(ctx);
    xmp_free_context(ctx);
    return 0;
}
