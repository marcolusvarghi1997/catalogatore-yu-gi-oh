#include <algorithm>
#include <cassert>
#include "../catalogatore/catalogatore.ino"

constexpr int ATTEMPT_MS = 50 + 4000 + 100;

void advance(unsigned count, bool ping = true) {
    for (unsigned i = 0; i < count; ++i) {
        if (ping && tick % 200 == 0) command("PING");
        loop();
    }
}

bool emitted(const char *line) {
    return std::find(Serial.lines.begin(), Serial.lines.end(), line) != Serial.lines.end();
}

void prepare(int level) {
    command("STOP");
    capturePending = false;
    command("CONFIG 300 100 50 2000 500 800 10000 0 650 100000 4000 20 100 40 120 800 1000 176500 300 1");
    assert(emitted("CONFIGURED"));
    Serial.lines.clear();
    pins[IR] = level;
    pulses[DC_PWM] = 0;
    attachments[SERVO] = 0;
}

bool stepper_on() {
    return std::any_of(std::begin(STEPPER), std::end(STEPPER), [](auto pin) { return pins[pin] == HIGH; });
}

void assert_stopped() {
    assert(pwm[DC_PWM] == 0 && pins[DC_IN1] == LOW && pins[DC_IN2] == LOW && !stepper_on());
}

void release_ir(const char *event) {
    pins[IR] = HIGH;
    advance(1);
    assert_stopped();
    assert(phase == RECOVERY_PAUSE && !emitted("IR_CLEAR") && !emitted(event));
    advance(249);
    assert_stopped();
    assert(!emitted("IR_CLEAR") && !emitted(event));
    advance(1);
    assert(emitted("IR_CLEAR") && emitted(event));
}

int main() {
    setup();
    assert(emitted("READY 11\n"));
    prepare(LOW);
    command("STATUS");
    assert(emitted("STATUS 11 IDLE 0\n"));
    command("RECOVERY_CYCLE");
    advance(55);
    assert(phase == RECOVERY_DC && pwm[DC_PWM] == 1843 && !stepper_on());
    release_ir("DONE");
    assert(phase == IDLE && pulses[DC_PWM] == 1 && attachments[SERVO] == 0);
    command("STOP");
    Serial.lines.clear();
    command("BEGIN");
    advance(900);
    assert(phase == WAIT_CAPTURE && emitted("CAPTURE") && !emitted("FEEDING"));
    assert(pulses[DC_PWM] == 1);
    assert_stopped();

    prepare(HIGH);
    command("RECOVERY_CYCLE");
    advance(251);
    assert(phase == IDLE && recoveryAttempt == 0 && pulses[DC_PWM] == 0 && emitted("DONE"));
    assert_stopped();

    prepare(LOW);
    command("RECOVERY_CYCLE");
    advance(15);
    release_ir("DONE");
    assert(phase == IDLE && pulses[DC_PWM] == 0 && !emitted("RECOVERING 1\n"));

    prepare(LOW);
    command("RECOVERY_CYCLE");
    advance(55);
    pins[IR] = HIGH;
    advance(80);
    assert_stopped();
    assert(!emitted("IR_CLEAR"));
    pins[IR] = LOW;
    advance(76);
    assert(recoveryAttempt == 2 && phase == RECOVERY_DC && !stepper_on());
    release_ir("DONE");

    prepare(LOW);
    command("RECOVERY_CYCLE");
    for (int bounce = 0; bounce < 4; ++bounce) {
        advance(15);
        pins[IR] = HIGH;
        advance(1);
        assert_stopped();
        pins[IR] = LOW;
        advance(100);
    }
    advance(55);
    assert(phase == RECOVERY_DC && pulses[DC_PWM] == 1 && recoveryAttempt == 1);
    advance(4 * ATTEMPT_MS);
    assert(phase == RECOVERY_DC && pulses[DC_PWM] == 5 && recoveryAttempt == 5 && !stepper_on());
    release_ir("DONE");
    assert(!emitted("RECOVERING 6\n"));

    prepare(LOW);
    command("RECOVERY_CYCLE");
    for (int attempt = 1; attempt <= 25; ++attempt) {
        advance(attempt == 1 ? 55 : ATTEMPT_MS);
        assert(recoveryAttempt == attempt);
        if (attempt <= 5) {
            assert(phase == RECOVERY_DC && pwm[DC_PWM] == 1843 && !stepper_on());
        } else {
            assert(phase == RECOVERY_FEED && pwm[DC_PWM] == 2662 && stepper_on());
        }
    }
    advance(ATTEMPT_MS);
    assert(phase == IDLE && emitted("ERR IR_BLOCKED\n") && !emitted("DONE"));
    assert(recoveryAttempt == 25 && pulses[DC_PWM] == 25 && !emitted("RECOVERING 26\n"));
    assert_stopped();

    prepare(LOW);
    command("RECOVERY_CYCLE");
    advance(24 * ATTEMPT_MS + 55);
    assert(recoveryAttempt == 25 && stepper_on());
    release_ir("DONE");
    assert(phase == IDLE && !emitted("ERR IR_BLOCKED\n"));

    prepare(LOW);
    command("BEGIN");
    advance(855);
    assert(phase == RECOVERY_DC && !stepper_on());
    release_ir("CAPTURE");
    assert(phase == WAIT_CAPTURE && pulses[DC_PWM] == 1 && !emitted("FEEDING"));
    advance(1000);
    assert_stopped();

    command("RETAKE 60");
    advance(801);
    command("EJECT");
    pins[IR] = LOW;
    advance(2 * 800 + 1000 + CLEAR_MS + 55);
    assert(phase == RECOVERY_DC && recoveryAttempt == 1);
    Serial.lines.clear();
    release_ir("CAPTURE");
    assert(phase == WAIT_CAPTURE && !emitted("DONE") && !emitted("FEEDING"));
    advance(1000);
    assert_stopped();
    command("RETAKE 60");
    advance(801);
    command("RETAKE 80");
    advance(801);
    command("EJECT");
    advance(2 * 800 + 1000 + CLEAR_STABLE_MS + 2);
    assert(phase == IDLE && emitted("DONE") && !emitted("FEEDING"));
    command("BEGIN");
    advance(52);
    assert(phase == FEED && emitted("FEEDING") && stepper_on());

    prepare(HIGH);
    command("BEGIN");
    advance(800 + 51);
    assert(phase == FEED && pwm[DC_PWM] == 1229 && !stepper_on());
    pins[IR] = LOW;
    advance(2);
    assert(phase == RECOVERY_START);
    assert_stopped();
    advance(50);
    assert(phase == RECOVERY_DC && pwm[DC_PWM] == 1843 && !stepper_on());
    release_ir("CAPTURE");
    assert(!emitted("FEEDING") && !emitted("DETECTED"));

    prepare(HIGH);
    command("BEGIN");
    advance(800 + 52);
    assert(phase == FEED && stepper_on() && emitted("FEEDING"));
    pins[IR] = LOW;
    advance(1);
    assert(phase == STEPPER_OVERRUN && emitted("DETECTED"));
    advance(500 + 800);
    assert(phase == WAIT_CAPTURE && emitted("CAPTURE"));
    assert_stopped();

    prepare(LOW);
    command("RECOVERY_CYCLE");
    advance(WATCHDOG_MS + 2, false);
    assert(phase == IDLE && emitted("ERR LINK_TIMEOUT\n"));
    assert_stopped();
    prepare(HIGH);
    command("STEPPER_PULSE");
    advance(2);
    assert(phase == MANUAL_STEPPER && stepper_on());
    command("SERVO_CYCLE");
    command("DC_PULSE");
    assert(emitted("ERR STATE") && emitted("ERR COMMAND"));
    advance(MANUAL_PULSE_MS - 2);
    assert(stepper_on() && !emitted("DONE"));
    advance(2);
    assert(phase == IDLE && emitted("DONE"));
    assert_stopped();
    assert(pulses[DC_PWM] == 0 && attachments[SERVO] == 0);

    prepare(HIGH);
    command("STEPPER_PULSE");
    advance(2);
    assert(stepper_on());
    command("STOP");
    assert(phase == IDLE && emitted("STOPPED") && !emitted("DONE"));
    assert_stopped();
    std::puts("14 scenari firmware ESP32 superati con IR, GPIO e PWM simulati.");
}
