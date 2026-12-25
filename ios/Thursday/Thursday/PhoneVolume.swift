import AVFoundation
import MediaPlayer
import UIKit

/// The iPhone's own volume, for the music player's slider while music plays on "This iPhone": the slider moves the
/// phone's volume, and the side buttons move the slider. iOS only lets an app set it through MPVolumeView's slider, so
/// one sits in the page, out of sight.
@MainActor
final class PhoneVolume {
    var onChange: (() -> Void)?
    private let view = MPVolumeView(frame: CGRect(x: -400, y: -400, width: 200, height: 40))
    private var watch: NSKeyValueObservation?
    private var checking: Task<Void, Never>?

    /// nil while something else has the phone's audio: iOS then repeats the last volume it knew, and the slider jumped
    /// back to it every 5 s (65%, 2026-12-25).
    var level: Int? { AudioHold.shared.held ? nil : Int((AVAudioSession.sharedInstance().outputVolume * 100).rounded()) }

    func attach(to parent: UIView) {
        view.isUserInteractionEnabled = false
        view.accessibilityElementsHidden = true
        parent.addSubview(view)
        watch = AVAudioSession.sharedInstance().observe(\.outputVolume) { [weak self] _, _ in
            DispatchQueue.main.async { self?.onChange?() }
        }
    }

    func set(_ level: Int) {
        guard let slider = view.subviews.lazy.compactMap({ $0 as? UISlider }).first else {
            VoiceLog.write("music: no volume slider from iOS")
            return
        }
        slider.setValue(Float(max(0, min(100, level))) / 100, animated: false)
        slider.sendActions(for: .valueChanged)
        checking?.cancel()
        checking = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(600))
            guard !Task.isCancelled, let self, abs((self.level ?? -100) - level) > 7 else { return }  // iOS moves in steps of ~6%
            let session = AVAudioSession.sharedInstance()
            VoiceLog.write("music: volume asked \(level)%, iPhone at \(self.level.map { "\($0)%" } ?? "unknown, audio held"), "
                + "its slider \(Int(slider.value * 100))%, \(session.mode.rawValue)")
            self.onChange?()  // the slider shows what it really is
        }
    }
}
