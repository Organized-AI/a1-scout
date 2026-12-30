import SwiftUI

@main struct A1ScoutApp: App {
    @State private var monitor = Monitor()
    var body: some Scene {
        WindowGroup { RootView(monitor: monitor) }
    }
}
