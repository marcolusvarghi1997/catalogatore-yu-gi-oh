#pragma once
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

constexpr int LOW = 0, HIGH = 1, INPUT = 0, OUTPUT = 1;
inline uint32_t tick = 0;
inline int pins[40]{}, pwm[40]{}, attachments[40]{}, pulses[40]{};

inline uint32_t millis() { return tick; }
inline uint32_t micros() { return tick * 1000; }
inline void delay(uint32_t time) { tick += time; }
inline void pinMode(uint8_t, int) {}
inline int digitalRead(uint8_t pin) { return pins[pin]; }
inline void digitalWrite(uint8_t pin, int value) { pins[pin] = value; }
inline bool ledcAttachChannel(uint8_t pin, int, int, int) { ++attachments[pin]; return true; }
inline bool ledcWrite(uint8_t pin, uint32_t value) { pwm[pin] = value; if (value) ++pulses[pin]; return true; }
inline void ledcDetach(uint8_t pin) { pwm[pin] = 0; }

struct SerialPort {
    std::vector<std::string> lines;
    void begin(int) {}
    void println(const char *line) { lines.emplace_back(line); }
    template<typename... Args> void printf(const char *format, Args... args) {
        char line[120];
        std::snprintf(line, sizeof(line), format, args...);
        lines.emplace_back(line);
    }
    int available() { return 0; }
    int read() { return -1; }
};
inline SerialPort Serial;
