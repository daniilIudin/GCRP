#import <Cocoa/Cocoa.h>
#include <string.h>
#include <unistd.h>

static NSString *controllerPath(void) {
    return [[[NSBundle mainBundle] bundlePath] stringByAppendingPathComponent:@"Contents/Helpers/GCRPController"];
}

@interface GCRPLauncher : NSObject <NSApplicationDelegate>
@property (strong) NSTask *task;
@end

@implementation GCRPLauncher

- (void)showLaunchError:(NSString *)detail {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"Не удалось открыть GCRP";
    alert.informativeText = detail;
    [NSApp activate];
    [alert runModal];
    [NSApp terminate:nil];
}

- (void)openPanel {
    if (self.task) {
        return;
    }
    self.task = [[NSTask alloc] init];
    self.task.executableURL = [NSURL fileURLWithPath:controllerPath()];
    __weak GCRPLauncher *launcher = self;
    self.task.terminationHandler = ^(NSTask *task) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (task.terminationStatus != 0) {
                [launcher showLaunchError:@"Сведения о запуске находятся в ~/Library/Application Support/GCRP/launcher.log."];
            } else {
                [NSApp terminate:nil];
            }
        });
    };
    NSError *error = nil;
    if (![self.task launchAndReturnError:&error]) {
        [self showLaunchError:error.localizedDescription];
    }
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    [self openPanel];
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)application hasVisibleWindows:(BOOL)hasVisibleWindows {
    [self openPanel];
    return NO;
}

@end

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc > 1 && strncmp(argv[1], "--", 2) == 0) {
            argv[0] = (char *)[controllerPath() fileSystemRepresentation];
            execv(argv[0], argv);
            perror("GCRPController");
            return 1;
        }
        NSApplication *application = [NSApplication sharedApplication];
        __attribute__((objc_precise_lifetime)) GCRPLauncher *launcher = [[GCRPLauncher alloc] init];
        application.delegate = launcher;
        [application run];
    }
    return 0;
}
