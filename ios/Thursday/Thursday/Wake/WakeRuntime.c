#include "WakeRuntime.h"
#if __has_include(<onnxruntime/onnxruntime_c_api.h>)
#include <onnxruntime/onnxruntime_c_api.h>
#else
#include <onnxruntime_c_api.h>
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct WakeModel {
    OrtSession *session;
    OrtMemoryInfo *memory;
    char *input, *output;
};

static const OrtApi *api(void) {
    static const OrtApi *found;
    if (!found) found = OrtGetApiBase()->GetApi(ORT_API_VERSION);
    return found;
}

/// Whether it went well; an error is written down (when there's somewhere to) and freed.
static int ok(OrtStatus *status, char *why, size_t size) {
    if (!status) return 1;
    if (why) snprintf(why, size, "%s", api()->GetErrorMessage(status));
    api()->ReleaseStatus(status);
    return 0;
}

WakeModel *wake_model_open(const char *path, char *why, size_t size) {
    const OrtApi *o = api();
    if (!o) { snprintf(why, size, "ONNX Runtime doesn't match its header"); return NULL; }
    static OrtEnv *env;  // one for the app, kept
    if (!env && !ok(o->CreateEnv(ORT_LOGGING_LEVEL_ERROR, "wake", &env), why, size)) return NULL;
    WakeModel *m = calloc(1, sizeof *m);
    OrtSessionOptions *options = NULL;
    OrtAllocator *allocator = NULL;
    int good = ok(o->CreateSessionOptions(&options), why, size)
        && ok(o->SetIntraOpNumThreads(options, 1), why, size)
        && ok(o->SetInterOpNumThreads(options, 1), why, size)
        // Threads that wait by spinning would keep a core awake between two 80 ms steps.
        && ok(o->AddSessionConfigEntry(options, "session.intra_op.allow_spinning", "0"), why, size)
        && ok(o->CreateSession(env, path, options, &m->session), why, size)
        && ok(o->CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &m->memory), why, size)
        && ok(o->GetAllocatorWithDefaultOptions(&allocator), why, size)
        && ok(o->SessionGetInputName(m->session, 0, allocator, &m->input), why, size)
        && ok(o->SessionGetOutputName(m->session, 0, allocator, &m->output), why, size);
    if (options) o->ReleaseSessionOptions(options);
    if (good) return m;
    wake_model_close(m);
    return NULL;
}

long wake_model_run(WakeModel *m, const float *input, const int64_t *shape, size_t rank, float *output, size_t capacity) {
    const OrtApi *o = api();
    size_t count = 1;
    for (size_t i = 0; i < rank; i++) count *= (size_t)shape[i];
    OrtValue *in = NULL, *out = NULL;
    OrtTensorTypeAndShapeInfo *info = NULL;
    float *data = NULL;
    size_t n = 0;
    const char *names[] = {m->input}, *wanted[] = {m->output};
    int good = ok(o->CreateTensorWithDataAsOrtValue(m->memory, (void *)input, count * sizeof(float), shape, rank,
                                                    ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &in), NULL, 0)
        && ok(o->Run(m->session, NULL, names, (const OrtValue *const *)&in, 1, wanted, 1, &out), NULL, 0)
        && ok(o->GetTensorTypeAndShape(out, &info), NULL, 0)
        && ok(o->GetTensorShapeElementCount(info, &n), NULL, 0)
        && ok(o->GetTensorMutableData(out, (void **)&data), NULL, 0);
    if (good) memcpy(output, data, (n < capacity ? n : capacity) * sizeof(float));
    if (info) o->ReleaseTensorTypeAndShapeInfo(info);
    if (in) o->ReleaseValue(in);
    if (out) o->ReleaseValue(out);
    return good ? (long)n : -1;
}

void wake_model_close(WakeModel *m) {
    if (!m) return;
    const OrtApi *o = api();
    OrtAllocator *allocator = NULL;
    if (ok(o->GetAllocatorWithDefaultOptions(&allocator), NULL, 0)) {
        if (m->input) ok(o->AllocatorFree(allocator, m->input), NULL, 0);
        if (m->output) ok(o->AllocatorFree(allocator, m->output), NULL, 0);
    }
    if (m->memory) o->ReleaseMemoryInfo(m->memory);
    if (m->session) o->ReleaseSession(m->session);
    free(m);
}
