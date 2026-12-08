#define PIN_BEDROOM_LIGHT     26
#define PIN_LIVING_ROOM_LIGHT 27
#define PIN_FAN               25

void setup() {
  Serial.begin(115200);

  pinMode(PIN_BEDROOM_LIGHT, OUTPUT);
  pinMode(PIN_LIVING_ROOM_LIGHT, OUTPUT);
  pinMode(PIN_FAN, OUTPUT);

  digitalWrite(PIN_BEDROOM_LIGHT, LOW);
  digitalWrite(PIN_LIVING_ROOM_LIGHT, LOW);
  digitalWrite(PIN_FAN, LOW);

  delay(500);
  Serial.println("READY:voxedge_esp32");
}

void setDevice(String device, bool turnOn) {
  int level = turnOn ? HIGH : LOW;

  if (device == "bedroom_light") {
    digitalWrite(PIN_BEDROOM_LIGHT, level);
    Serial.println("OK:bedroom_light:" + String(turnOn ? "ON" : "OFF"));
  } else if (device == "living_room_light") {
    digitalWrite(PIN_LIVING_ROOM_LIGHT, level);
    Serial.println("OK:living_room_light:" + String(turnOn ? "ON" : "OFF"));
  } else if (device == "fan") {
    digitalWrite(PIN_FAN, level);
    Serial.println("OK:fan:" + String(turnOn ? "ON" : "OFF"));
  } else {
    Serial.println("ERR:unknown_device:" + device);
  }
}

void loop() {
  if (Serial.available()) {
    String line = Serial.readStringUntil('\n');
    line.trim();
    if (line.length() == 0) return;

    int sep = line.indexOf(':');
    if (sep == -1) {
      Serial.println("ERR:expected_device:ACTION");
      return;
    }

    String device = line.substring(0, sep);
    String action = line.substring(sep + 1);
    device.trim();
    action.trim();
    action.toUpperCase();

    if (action == "ON") {
      setDevice(device, true);
    } else if (action == "OFF") {
      setDevice(device, false);
    } else {
      Serial.println("ERR:unknown_action:" + action);
    }
  }
}