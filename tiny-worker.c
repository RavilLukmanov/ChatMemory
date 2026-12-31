// One process per note. No temporary files. Linux, libopusfile and TinyASR.
#include <stdio.h>
#include <opusfile.h>
#include "tinyasr.h"

static unsigned char input[524289];
static float pcm[160000];
static float block[5760];
static size_t emitted;

static int drain(tinyasr_file *f) {
    const char *part;
    while ((part = tinyasr_file_next(f))) {
        size_t n = 0;
        while (n < 16384 && part[n]) n++;
        emitted += n + 1;
        if (emitted > 16384 || puts(part) < 0) return 1;
    }
    return 0;
}

int main(void) {
    size_t n = fread(input, 1, sizeof input, stdin);
    if (!n || n == sizeof input || ferror(stdin)) return 1;
    OggOpusFile *o = op_open_memory(input, n, NULL);
    if (!o || op_link_count(o) != 1 || op_channel_count(o, 0) != 1) return 1;
    int count = 0, samples = 0, k;
    float sum = 0;
    while ((k = op_read_float(o, block, 5760, NULL)) > 0) {
        if (samples + k > 480000) return 1;
        for (int j = 0; j < k; j++) {
            sum += block[j];
            if (++samples % 3 == 0) {
                float x = sum/3;
                pcm[count++] = x > 1 ? 1 : x < -1 ? -1 : x;
                sum = 0;
            }
        }
    }
    op_free(o);
    if (k < 0 || !count) return 1;
    char err[256];
    tinyasr_models *m = tinyasr_load_file("/asr", "/vad", err, sizeof err);
    if (!m) return 1;
    tinyasr_set_threads(m, 1);
    tinyasr_file *f = tinyasr_file_new(m, "ru", 1, err, sizeof err);
    if (!f) return 1;
    tinyasr_file_push(f, pcm, count);
    if (drain(f)) return 1;
    tinyasr_file_finish(f);
    int rc = drain(f);
    tinyasr_file_free(f);
    tinyasr_free(m);
    return rc;
}
