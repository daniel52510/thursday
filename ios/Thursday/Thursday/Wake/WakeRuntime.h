#include <stddef.h>
#include <stdint.h>

/// One ONNX model on the CPU, one thread (ONNX Runtime's C API, which Swift can't call comfortably itself).
typedef struct WakeModel WakeModel;

/// NULL when it doesn't load; `why` then says what ONNX Runtime said.
WakeModel *_Nullable wake_model_open(const char *_Nonnull path, char *_Nonnull why, size_t why_size);
/// Runs it on one float input; returns how many floats came out (at most `capacity` are written), or -1.
long wake_model_run(WakeModel *_Nonnull model, const float *_Nonnull input, const int64_t *_Nonnull shape, size_t rank,
                    float *_Nonnull output, size_t capacity);
void wake_model_close(WakeModel *_Nullable model);
