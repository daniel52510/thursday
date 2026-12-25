#import "AudioPlay.h"

NSString *_Nullable THPlay(AVAudioPlayerNode *player) {
    @try {
        [player play];
        return nil;
    } @catch (NSException *e) {
        return e.reason ?: e.name;
    }
}
