#include <Arduino.h>
#include <cstdio>
#include <cstring>

constexpr uint8_t DC_PWM = 27;
constexpr uint8_t DC_IN1 = 26;
constexpr uint8_t DC_IN2 = 25;
constexpr uint8_t STEPPER[] = {19, 18, 17, 16};
constexpr uint8_t SERVO = 21;
constexpr uint8_t IR = 23;
constexpr uint8_t HALF_STEPS[] = {0b0001, 0b0011, 0b0010, 0b0110,
                                  0b0100, 0b1100, 0b1000, 0b1001};

constexpr uint32_t WATCHDOG_MS = 2000;
constexpr uint32_t CLEAR_MS = 1000;
constexpr uint32_t CLEAR_STABLE_MS = 250;
constexpr int PROTOCOL_VERSION = 11;
constexpr int MANUAL_DC_DUTY = 600;
constexpr uint32_t MANUAL_PULSE_MS = 500;
constexpr int RECOVERY_DC_DUTY = 450;
constexpr int RECOVERY_DC_ATTEMPTS = 5;
constexpr int RECOVERY_BOTH_MAX = 20;
constexpr int SECOND_PHOTO_DEG = 60;
constexpr int FINAL_PHOTO_DEG = 80;

// Set by scanner.py. Duty is in thousandths, delays in ms except step periods in µs.
struct Settings {
    int duty, pwmHz, dcStartMs, stepUs, stepOverrunMs, dcOverrunMs, detectMs, polarity;
    int recoveryDuty, recoveryStepUs, recoveryMs, recoveryMax, recoveryPauseMs;
    int closedDeg, openDeg, servoMs, openMs, captureMs;
    int boostDuty, boostMs;
};
Settings settings{};

enum Phase { IDLE, INITIAL_HOME, DC_START, FEED, STEPPER_OVERRUN, DC_OVERRUN,
             RECOVERY_START, RECOVERY_DC, RECOVERY_FEED, RECOVERY_PAUSE,
             WAIT_CAPTURE, RETAKE_POSITION, WAIT_RETAKE_CAPTURE,
             EJECT_OPEN, EJECT_HOME, WAIT_CLEAR, MANUAL_DC, MANUAL_STEPPER };
const char *const PHASE_NAMES[] = {"IDLE", "HOMING", "DC_START", "FEED", "STEPPER_OVERRUN",
                                   "DC_OVERRUN", "RECOVERY_START", "RECOVERY_DC",
                                   "RECOVERY_FEED", "RECOVERY_PAUSE", "CAPTURE",
                                   "RETAKE_POSITION", "RETAKE_CAPTURE", "EJECT_OPEN", "EJECT_HOME", "WAIT_CLEAR",
                                   "MANUAL_DC", "MANUAL_STEPPER"};
Phase phase = IDLE;
bool dcPwmReady = false;
bool dcBoost = false;
bool feedHasStepped = false;
bool servoAttached = false;
bool homed = false;
bool platformOnly = false;
bool manualRecovery = false;
bool capturePending = false;
bool waitingForClear = false;
int recoveryAttempt = 0;
int captureAngle = 0;
uint8_t stepIndex = 0;
uint32_t enteredAt = 0;
uint32_t lastPing = 0;
uint32_t lastStep = 0;
uint32_t dcStartedAt = 0;
uint32_t clearSince = 0;

void enter(Phase next, uint32_t now) {
    phase = next;
    enteredAt = now;
}

bool irBlocked() {
    return digitalRead(IR) == settings.polarity;
}

bool irStableClear(uint32_t now) {
    if (irBlocked()) {
        waitingForClear = false;
    } else if (!waitingForClear) {
        waitingForClear = true;
        clearSince = now;
    }
    return waitingForClear && now - clearSince >= CLEAR_STABLE_MS;
}

void stopStepper() {
    for (uint8_t pin : STEPPER) {
        digitalWrite(pin, LOW);
    }
}

void stepWhenDue(uint32_t nowUs, uint32_t period) {
    if (nowUs - lastStep >= period) {
        lastStep = nowUs - lastStep < 2 * period ? lastStep + period : nowUs;
        for (uint8_t i = 0; i < sizeof(STEPPER); ++i) {
            digitalWrite(STEPPER[i], (HALF_STEPS[stepIndex] >> i) & 1);
        }
        stepIndex = (stepIndex + 1) % sizeof(HALF_STEPS);
    }
}

void stopDc() {
    dcBoost = false;
    if (dcPwmReady && !ledcWrite(DC_PWM, 0)) {
        ledcDetach(DC_PWM);
        dcPwmReady = false;
    }
    if (!dcPwmReady) {
        pinMode(DC_PWM, OUTPUT);
        digitalWrite(DC_PWM, LOW);
    }
    digitalWrite(DC_IN1, LOW);
    digitalWrite(DC_IN2, LOW);
}

void detachServo() {
    if (servoAttached) {
        ledcWrite(SERVO, 0);
        ledcDetach(SERVO);
        servoAttached = false;
    }
    pinMode(SERVO, OUTPUT);
    digitalWrite(SERVO, LOW);
}

void stopAll() {
    stopStepper();
    stopDc();
    detachServo();
    phase = IDLE;
}

void fail(const char *reason) {
    stopAll();
    Serial.printf("ERR %s\n", reason);
}

bool setDcDuty(int duty) {
    if (dcPwmReady && ledcWrite(DC_PWM, (duty * 4095 + 500) / 1000)) {
        return true;
    }
    fail("DC_PWM");
    return false;
}

bool setServo(int angle) {
    if (!servoAttached) {
        // Channels 0 and 2 use different timers on the ESP32.
        servoAttached = ledcAttachChannel(SERVO, 50, 16, 2);
    }
    const uint32_t pulse = 800 + (1400 * angle + 135) / 270;
    const uint32_t duty = (pulse * 65536 + 10000) / 20000;
    if (servoAttached && ledcWrite(SERVO, duty)) {
        return true;
    }
    fail("SERVO_PWM");
    return false;
}

void startEjection(uint32_t now) {
    homed = false;
    if (setServo(settings.openDeg)) {
        enter(EJECT_OPEN, now);
    }
}

void startCapture(uint32_t now) {
    captureAngle = settings.closedDeg;
    enter(WAIT_CAPTURE, now);
    Serial.println("CAPTURE");
}

void finishRecovery(uint32_t now) {
    stopStepper();
    stopDc();
    if (!dcPwmReady) {
        fail("DC_PWM");
        return;
    }
    Serial.println("IR_CLEAR");
    if (manualRecovery) {
        enter(IDLE, now);
        Serial.println("DONE");
    } else {
        startCapture(now);
    }
}

void startRecoveryAttempt(uint32_t now) {
    capturePending = true;
    waitingForClear = false;
    enter(RECOVERY_START, now);
}

void startCycle(uint32_t now) {
    if (irBlocked()) {
        startRecoveryAttempt(now);
    } else if (capturePending) {
        startCapture(now);
    } else {
        enter(DC_START, now);
    }
}

bool inRange(int value, int lower, int upper) {
    return value >= lower && value <= upper;
}

void configure(const char *args) {
    Settings next{};
    char extra;
    if (sscanf(args, "%4d %5d %5d %7d %5d %5d %6d %1d %4d %7d %5d %3d %5d "
                     "%3d %3d %5d %5d %6d %4d %5d %c",
               &next.duty, &next.pwmHz, &next.dcStartMs, &next.stepUs,
               &next.stepOverrunMs, &next.dcOverrunMs, &next.detectMs, &next.polarity,
               &next.recoveryDuty, &next.recoveryStepUs, &next.recoveryMs,
               &next.recoveryMax, &next.recoveryPauseMs, &next.closedDeg,
               &next.openDeg, &next.servoMs, &next.openMs, &next.captureMs,
               &next.boostDuty, &next.boostMs, &extra) != 20 ||
        !inRange(next.duty, 0, 1000) || !inRange(next.pwmHz, 1, 10000) ||
        !inRange(next.dcStartMs, 0, 5000) || !inRange(next.stepUs, 1000, 1000000) ||
        !inRange(next.stepOverrunMs, 0, 30000) || !inRange(next.dcOverrunMs, 0, 30000) ||
        !inRange(next.detectMs, 100, 120000) || !inRange(next.polarity, LOW, HIGH) ||
        !inRange(next.recoveryDuty, 0, 1000) || !inRange(next.recoveryStepUs, 1000, 1000000) ||
        !inRange(next.recoveryMs, 1, 30000) || !inRange(next.recoveryMax, 1, RECOVERY_BOTH_MAX) ||
        !inRange(next.recoveryPauseMs, 0, 30000) || !inRange(next.closedDeg, 0, 270) ||
        !inRange(next.openDeg, FINAL_PHOTO_DEG + 1, 270) || next.closedDeg >= SECOND_PHOTO_DEG ||
        !inRange(next.servoMs, 0, 30000) ||
        !inRange(next.boostDuty, next.duty, 1000) || !inRange(next.boostMs, 1, 5000) ||
        !inRange(next.openMs, 0, 30000) || !inRange(next.captureMs, 5000, 300000)) {
        Serial.println("ERR CONFIG");
        return;
    }
    stopDc();
    if (dcPwmReady && settings.pwmHz != next.pwmHz) {
        ledcDetach(DC_PWM);
        dcPwmReady = false;
    }
    if (!dcPwmReady) {
        dcPwmReady = ledcAttachChannel(DC_PWM, next.pwmHz, 12, 0);
    }
    stopDc();
    if (!dcPwmReady) {
        fail("DC_PWM");
        return;
    }
    settings = next;
    homed = false;
    Serial.println("CONFIGURED");
}

void command(const char *line) {
    const uint32_t now = millis();
    if (strcmp(line, "STATUS") == 0) {
        Serial.printf("STATUS %d %s %d\n", PROTOCOL_VERSION, PHASE_NAMES[phase], digitalRead(IR));
        return;
    }
    if (strcmp(line, "PING") == 0) {
        lastPing = now;
        return;
    }
    if (strcmp(line, "STOP") == 0) {
        stopAll();
        Serial.println("STOPPED");
        return;
    }
    if (strncmp(line, "RETAKE ", 7) == 0) {
        if (phase != WAIT_CAPTURE && phase != WAIT_RETAKE_CAPTURE) {
            Serial.println("ERR STATE");
            return;
        }
        int angle;
        char extra;
        const int expected = phase == WAIT_CAPTURE ? SECOND_PHOTO_DEG :
                             captureAngle == SECOND_PHOTO_DEG ? FINAL_PHOTO_DEG : -1;
        if (sscanf(line + 7, "%3d %c", &angle, &extra) != 1 ||
            expected < 0 || angle != expected) {
            Serial.println("ERR ANGLE");
            return;
        }
        lastPing = now;
        homed = false;
        if (setServo(angle)) {
            captureAngle = angle;
            enter(RETAKE_POSITION, now);
        }
        return;
    }
    if (strcmp(line, "EJECT") == 0) {
        if (phase != WAIT_RETAKE_CAPTURE) {
            Serial.println("ERR STATE");
            return;
        }
        lastPing = now;
        recoveryAttempt = 0;
        startEjection(now);
        return;
    }

    if (strncmp(line, "CONFIG ", 7) == 0) {
        if (phase == IDLE) {
            configure(line + 7);
        } else {
            Serial.println("ERR STATE");
        }
        return;
    }
    const bool platform = strcmp(line, "RECOVER") == 0;
    const bool stepper = strcmp(line, "STEPPER_PULSE") == 0;
    const bool motor = strcmp(line, "DC_PULSE") == 0;
    const bool recovery = strcmp(line, "RECOVERY_CYCLE") == 0;
    if (platform || motor || stepper || recovery || strcmp(line, "BEGIN") == 0) {
        if (phase != IDLE) {
            Serial.println("ERR STATE");
            return;
        }
        if (settings.pwmHz == 0 || !dcPwmReady) {
            Serial.println("ERR CONFIG");
            return;
        }
        lastPing = now;
        if (motor) {
            digitalWrite(DC_IN1, HIGH);
            if (setDcDuty(MANUAL_DC_DUTY)) {
                enter(MANUAL_DC, now);
            }
            return;
        }
        if (stepper) {
            lastStep = micros() - settings.stepUs;
            enter(MANUAL_STEPPER, now);
            return;
        }
        platformOnly = platform;
        manualRecovery = recovery;
        waitingForClear = false;
        recoveryAttempt = 0;
        if (recovery) {
            if (irBlocked()) {
                startRecoveryAttempt(now);
            } else {
                enter(RECOVERY_PAUSE, now);
            }
        } else if (platformOnly) {
            startEjection(now);
        } else if (homed) {
            startCycle(now);
        } else if (setServo(settings.closedDeg)) {
            enter(INITIAL_HOME, now);
        }
        return;
    }
    Serial.println("ERR COMMAND");
}

void readSerial() {
    static char line[128];
    static size_t length = 0;
    static bool invalid = false;
    for (int n = 0; n < 64 && Serial.available(); ++n) {
        const int c = Serial.read();
        if (c == '\n') {
            if (invalid) {
                Serial.println("ERR COMMAND");
            } else if (length > 0) {
                line[length] = '\0';
                command(line);
            }
            length = 0;
            invalid = false;
        } else if (c != '\r') {
            if (c < 32 || c > 126 || length >= sizeof(line) - 1) {
                invalid = true;
            } else if (!invalid) {
                line[length++] = static_cast<char>(c);
            }
        }
    }
}

void setup() {
    pinMode(DC_PWM, OUTPUT);
    pinMode(DC_IN1, OUTPUT);
    pinMode(DC_IN2, OUTPUT);
    pinMode(IR, INPUT);
    for (uint8_t pin : STEPPER) {
        pinMode(pin, OUTPUT);
    }
    stopAll();
    Serial.begin(115200);
    Serial.printf("READY %d\n", PROTOCOL_VERSION);
}

void loop() {
    const uint32_t now = millis();
    const uint32_t nowUs = micros();
    const uint32_t elapsed = now - enteredAt;
    if (phase != IDLE && now - lastPing >= WATCHDOG_MS) {
        fail("LINK_TIMEOUT");
    }
    if (dcBoost && now - dcStartedAt >= static_cast<uint32_t>(settings.boostMs)) {
        dcBoost = false;
        setDcDuty(settings.duty);
    }
    switch (phase) {
        case IDLE:
            break;
        case INITIAL_HOME:
            if (elapsed >= static_cast<uint32_t>(settings.servoMs)) {
                detachServo();
                homed = true;
                startCycle(now);
            }
            break;
        case MANUAL_DC:
            if (elapsed >= MANUAL_PULSE_MS) {
                stopDc();
                if (dcPwmReady) {
                    enter(IDLE, now);
                    Serial.println("DONE");
                } else {
                    fail("DC_PWM");
                }
            }
            break;
        case MANUAL_STEPPER:
            if (elapsed >= MANUAL_PULSE_MS) {
                stopStepper();
                enter(IDLE, now);
                Serial.println("DONE");
            } else {
                stepWhenDue(nowUs, settings.stepUs);
            }
            break;
        case DC_START: {
            if (irBlocked()) {
                startRecoveryAttempt(now);
            } else if (elapsed >= static_cast<uint32_t>(settings.dcStartMs)) {
                digitalWrite(DC_IN1, HIGH);
                if (!setDcDuty(settings.boostDuty)) {
                    break;
                }
                lastStep = nowUs - settings.stepUs;
                enter(FEED, now);
                feedHasStepped = false;
                dcBoost = true;
                dcStartedAt = now;
            }
            break;
        }
        case FEED:
            if (irBlocked()) {
                if (feedHasStepped) {
                    enter(STEPPER_OVERRUN, now);
                    Serial.println("DETECTED");
                } else {
                    stopDc();
                    if (dcPwmReady) {
                        startRecoveryAttempt(now);
                    } else {
                        fail("DC_PWM");
                    }
                }
            } else if (elapsed >= static_cast<uint32_t>(settings.detectMs)) {
                fail("DETECT_TIMEOUT");
            } else {
                stepWhenDue(nowUs, settings.stepUs);
                if (!feedHasStepped) {
                    feedHasStepped = true;
                    Serial.println("FEEDING");
                }
            }
            break;
        case STEPPER_OVERRUN:
            if (elapsed >= static_cast<uint32_t>(settings.stepOverrunMs)) {
                stopStepper();
                enter(DC_OVERRUN, now);
                Serial.println("STEPPER_STOPPED");
            } else {
                stepWhenDue(nowUs, settings.stepUs);
            }
            break;
        case DC_OVERRUN:
            if (elapsed >= static_cast<uint32_t>(settings.dcOverrunMs)) {
                stopDc();
                if (dcPwmReady) {
                    startCapture(now);
                } else {
                    fail("DC_PWM");
                }
            }
            break;
        case RECOVERY_START:
        case RECOVERY_DC:
        case RECOVERY_FEED: {
            const bool clear = !irBlocked();
            if (clear || (phase != RECOVERY_START && elapsed >= static_cast<uint32_t>(settings.recoveryMs))) {
                stopStepper();
                stopDc();
                if (dcPwmReady) {
                    waitingForClear = clear;
                    clearSince = now;
                    enter(RECOVERY_PAUSE, now);
                } else {
                    fail("DC_PWM");
                }
            } else if (phase == RECOVERY_START && elapsed >= static_cast<uint32_t>(settings.dcStartMs)) {
                const bool dcOnly = recoveryAttempt < RECOVERY_DC_ATTEMPTS;
                digitalWrite(DC_IN1, HIGH);
                if (setDcDuty(dcOnly ? RECOVERY_DC_DUTY : settings.recoveryDuty)) {
                    ++recoveryAttempt;
                    Serial.printf("RECOVERING %d\n", recoveryAttempt);
                    lastStep = nowUs - settings.recoveryStepUs;
                    enter(dcOnly ? RECOVERY_DC : RECOVERY_FEED, now);
                }
            } else if (phase == RECOVERY_FEED) {
                stepWhenDue(nowUs, settings.recoveryStepUs);
            }
            break;
        }
        case RECOVERY_PAUSE:
            // Conferma l'IR libero a motori fermi, anche all'ultimo tentativo.
            if (irStableClear(now)) {
                finishRecovery(now);
            } else if (!waitingForClear && elapsed >= static_cast<uint32_t>(settings.recoveryPauseMs)) {
                if (recoveryAttempt >= RECOVERY_DC_ATTEMPTS + settings.recoveryMax) {
                    fail("IR_BLOCKED");
                } else {
                    startRecoveryAttempt(now);
                }
            }
            break;
        case RETAKE_POSITION:
            if (elapsed >= static_cast<uint32_t>(settings.servoMs)) {
                enter(WAIT_RETAKE_CAPTURE, now);
                Serial.println("RETAKE_READY");
            }
            break;
        case WAIT_CAPTURE:
        case WAIT_RETAKE_CAPTURE:
            if (elapsed >= static_cast<uint32_t>(settings.captureMs)) {
                fail("CAPTURE_TIMEOUT");
            }
            break;
        case EJECT_OPEN:
            if (elapsed >= static_cast<uint32_t>(settings.servoMs + settings.openMs) &&
                setServo(settings.closedDeg)) {
                enter(EJECT_HOME, now);
            }
            break;
        case EJECT_HOME:
            if (elapsed >= static_cast<uint32_t>(settings.servoMs)) {
                detachServo();
                homed = true;
                if (platformOnly) {
                    enter(IDLE, now);
                    Serial.println("DONE");
                } else {
                    waitingForClear = false;
                    enter(WAIT_CLEAR, now);
                }
            }
            break;
        case WAIT_CLEAR:
            if (irStableClear(now)) {
                capturePending = false;
                enter(IDLE, now);
                Serial.println("DONE");
                break;
            }
            if (!waitingForClear && elapsed >= CLEAR_MS) {
                startRecoveryAttempt(now);
            }
            break;
    }
    readSerial();
    delay(1);
}
