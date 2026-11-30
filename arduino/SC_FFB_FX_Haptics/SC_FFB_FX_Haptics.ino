// SC FFB FX -> Arduino haptics example
//
// SC FFB FX (with "haptic_serial_enabled": true) sends one line per update, ~60/s:
//   G:0.42,GF:0.00,MS:0.00,HT:0.18,HS:0.00,CR:0.00,SS:0.00
// Each value is 0.00 .. 1.00:
//   G  = G-force level        GF = gunfire           MS = missile launch kick
//   HT = hit jerk             HS = constant hits     CR = crash / explosion
//   SS = stick shaker (5.0+)
//
// This sketch maps each channel to a PWM pin. Drive vibration motors / solenoids through a
// transistor or motor driver (never straight from the pin), or feed a bass-shaker amp.
// All outputs drop to 0 if no line arrives for 500 ms (program closed, cable pulled).
// Tested to compile for Arduino Uno/Nano (PWM pins 3, 5, 6, 9, 10, 11).

const long BAUD = 115200;          // match "haptic_serial_baud" in config.json

struct Channel { const char* key; int pin; float level; };
Channel channels[] = {
  {"GF", 3,  0},   // gunfire        -> motor 1
  {"HT", 5,  0},   // hit jerk       -> motor 2
  {"HS", 5,  0},   // constant hits  -> motor 2 (the louder of HT/HS wins)
  {"CR", 6,  0},   // crash          -> motor 3
  {"MS", 9,  0},   // missile kick   -> motor 4
  {"SS", 10, 0},   // stick shaker   -> motor 5
  {"G",  11, 0},   // G-force level  -> e.g. a fan or a seat pressure actuator
};
const int N = sizeof(channels) / sizeof(channels[0]);

char line[96];
int len = 0;
unsigned long lastLine = 0;

void setup() {
  Serial.begin(BAUD);
  for (int i = 0; i < N; i++) { pinMode(channels[i].pin, OUTPUT); analogWrite(channels[i].pin, 0); }
}

void applyOutputs() {
  // Several channels can share a pin: drive each pin at the strongest of its channels.
  for (int i = 0; i < N; i++) {
    float best = 0;
    for (int j = 0; j < N; j++)
      if (channels[j].pin == channels[i].pin && channels[j].level > best) best = channels[j].level;
    analogWrite(channels[i].pin, (int)(constrain(best, 0.0, 1.0) * 255));
  }
}

void parseLine(char* s) {
  // "KEY:value,KEY:value,..."
  for (char* tok = strtok(s, ","); tok; tok = strtok(NULL, ",")) {
    char* colon = strchr(tok, ':');
    if (!colon) continue;
    *colon = 0;
    float v = atof(colon + 1);
    for (int i = 0; i < N; i++)
      if (strcmp(tok, channels[i].key) == 0) channels[i].level = v;
  }
  lastLine = millis();
  applyOutputs();
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') { line[len] = 0; parseLine(line); len = 0; }
    else if (c != '\r' && len < (int)sizeof(line) - 1) line[len++] = c;
  }
  if (lastLine && millis() - lastLine > 500) {        // lost the stream: stop everything
    for (int i = 0; i < N; i++) channels[i].level = 0;
    applyOutputs();
    lastLine = 0;
  }
}
