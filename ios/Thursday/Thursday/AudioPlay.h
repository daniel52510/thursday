#import <AVFAudio/AVFAudio.h>

NS_ASSUME_NONNULL_BEGIN

/// [player play], with the exception it raises when the audio isn't really running ("player did not see an IO cycle",
/// "engine is not running") returned as text: Swift can't catch it, so it took the whole app down (2026-12-24).
/// nil: it plays.
NSString *_Nullable THPlay(AVAudioPlayerNode *player);

NS_ASSUME_NONNULL_END
