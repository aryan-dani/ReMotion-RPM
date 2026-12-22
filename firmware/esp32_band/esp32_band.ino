/*
 * ReMotion-RPM Custom Wearable Band (ESP32-S3 DevKitC-1)
 * STATUS: REFERENCE FIRMWARE - NOT YET COMPILED OR VALIDATED ON PHYSICAL HARDWARE.
 *
 * Sensors mapped on I2C bus (SDA=GPIO8, SCL=GPIO9):
 *   - MAX30102 : Optical PPG (HR, SpO2, experimental PPG-derived RR estimate)
 *   - MAX30205 : Contact skin temperature (requires offset calibration to core temp)
 *   - MPU6050  : 6-axis IMU (activity level, motion artifact gating, secondary fall flag)
 *
 * Blood Pressure note:
 *   A bare wrist MAX30102 cannot provide clinically reliable continuous BP.
 *   Pair an optional BLE oscillometric cuff (standard Blood Pressure Service 0x1810)
 *   and set bp_source="ble_cuff" on spot-check readings; otherwise tag "simulated"
 *   or "manual_spot_check".
 *
 * Store-and-forward:
 *   Uses LittleFS (/queue.jsonl) as a persistent FIFO outbox matching
 *   edge_client/local_buffer.py when Wi-Fi drops, replaying ordered batches
 *   to POST /api/ingest/batch with idempotent (patient_id, device_id, seq).
 */

#include <Arduino.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <Wire.h>
#include <time.h>

#include "config.h"

static const char *QUEUE_PATH = "/queue.jsonl";
static const unsigned long SAMPLE_INTERVAL_MS = 2000;
static const size_t MAX_BATCH_LINES = 25;
static const size_t MAX_QUEUE_BYTES = 128 * 1024;

Preferences prefs;
uint32_t seqCounter = 0;
unsigned long lastSampleMs = 0;

struct BandSample {
  float hr;
  float spo2;
  float tempC;
  float rr;
  float sbp;
  float dbp;
  float activityLevel;
  float signalQuality;
  bool ppgOk;
  bool tempOk;
  bool imuOk;
  const char *bpSource;
  bool fallDetected;
  float fallConfidence;
  const char *activityState;
  float batteryPct;
  int rssiDbm;
};

static uint32_t nextSeq() {
  seqCounter += 1;
  prefs.putUInt("seq", seqCounter);
  return seqCounter;
}

static float readBatteryPct() {
  int raw = analogRead(BATTERY_ADC_PIN);
  // Assuming 2:1 resistor divider from 3.7V LiPo (3.3V empty -> 4.2V full)
  float voltage = (raw / 4095.0f) * 3.3f * 2.0f;
  float pct = (voltage - 3.3f) / (4.2f - 3.3f) * 100.0f;
  return constrain(pct, 0.0f, 100.0f);
}

static String isoTimestampUtc() {
  time_t now;
  time(&now);
  struct tm utc;
  gmtime_r(&now, &utc);
  char buf[32];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &utc);
  return String(buf);
}

static BandSample readSensorsStub() {
  // Replace these placeholders with SparkFun MAX3010x, Protocentral MAX30205,
  // and Adafruit MPU6050 driver calls during PCB bring-up.
  BandSample s;
  s.hr = 72.0f;
  s.spo2 = 97.0f;
  s.tempC = 35.5f + SKIN_TO_CORE_OFFSET_C;  // Skin temp + calibration offset
  s.rr = 16.0f;                             // Experimental PPG-envelope RR estimate
  s.sbp = 124.0f;                           // Spot-check placeholder (BLE cuff 0x1810)
  s.dbp = 78.0f;
  s.activityLevel = 0.10f;
  s.signalQuality = 0.95f;
  s.ppgOk = true;
  s.tempOk = true;
  s.imuOk = true;
  s.bpSource = "manual_spot_check";
  s.fallDetected = false;
  s.fallConfidence = 0.0f;
  s.activityState = "rest";
  s.batteryPct = readBatteryPct();
  s.rssiDbm = WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : -100;
  return s;
}

static String buildPacketJson(const BandSample &s, uint32_t seq, bool buffered) {
  String json = "{";
  json += "\"device_id\":\"" DEVICE_ID "\",";
  json += "\"patient_id\":\"" PATIENT_ID "\",";
  json += "\"seq\":" + String(seq) + ",";
  json += "\"timestamp\":\"" + isoTimestampUtc() + "\",";
  json += "\"hr\":" + String(s.hr, 1) + ",";
  json += "\"spo2\":" + String(s.spo2, 1) + ",";
  json += "\"temp_c\":" + String(s.tempC, 2) + ",";
  json += "\"rr\":" + String(s.rr, 1) + ",";
  json += "\"systolic_bp\":" + String(s.sbp, 1) + ",";
  json += "\"diastolic_bp\":" + String(s.dbp, 1) + ",";
  json += "\"activity_level\":" + String(s.activityLevel, 2) + ",";
  json += "\"signal_quality\":" + String(s.signalQuality, 2) + ",";
  json += "\"buffered_offline\":" + String(buffered ? "true" : "false") + ",";
  json += "\"source\":\"esp32_band\",";
  json += "\"battery_pct\":" + String(s.batteryPct, 1) + ",";
  json += "\"rssi_dbm\":" + String(s.rssiDbm) + ",";
  json += "\"firmware_version\":\"" FIRMWARE_VERSION "\",";
  json += "\"sensor_health\":{";
  json += "\"ppg_ok\":" + String(s.ppgOk ? "true" : "false") + ",";
  json += "\"temp_ok\":" + String(s.tempOk ? "true" : "false") + ",";
  json += "\"imu_ok\":" + String(s.imuOk ? "true" : "false") + ",";
  json += "\"bp_source\":\"" + String(s.bpSource) + "\"},";
  json += "\"pose_context\":{";
  json += "\"activity_state\":\"" + String(s.activityState) + "\",";
  json += "\"exercise_type\":\"none\",\"rep_count\":0,\"rep_quality\":100.0,";
  json += "\"rom_deg\":0.0,\"movement_speed\":" + String(s.activityLevel, 2) + ",";
  json += "\"fall_detected\":" + String(s.fallDetected ? "true" : "false") + ",";
  json += "\"fall_confidence\":" + String(s.fallConfidence, 2) + "}";
  json += "}";
  return json;
}

static void appendQueue(const String &line) {
  File check = LittleFS.open(QUEUE_PATH, FILE_READ);
  if (check && check.size() > MAX_QUEUE_BYTES) {
    check.close();
    // Bounded ring safeguard: drop oldest log file if flash cap exceeded
    LittleFS.remove(QUEUE_PATH);
  } else if (check) {
    check.close();
  }
  File f = LittleFS.open(QUEUE_PATH, FILE_APPEND);
  if (f) {
    f.println(line);
    f.close();
  }
}

static bool postBatch(const String &payload) {
  HTTPClient http;
  http.begin(API_BATCH_URL);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", "Bearer " API_BEARER_TOKEN);
  int code = http.POST(payload);
  http.end();
  return code >= 200 && code < 300;
}

static void flushQueueIfConnected() {
  if (WiFi.status() != WL_CONNECTED || !LittleFS.exists(QUEUE_PATH)) {
    return;
  }
  File f = LittleFS.open(QUEUE_PATH, FILE_READ);
  if (!f || f.size() == 0) {
    if (f) f.close();
    return;
  }

  String batch = "{\"packets\":[";
  size_t count = 0;
  String remainder = "";

  while (f.available()) {
    String line = f.readStringUntil('\n');
    line.trim();
    if (line.length() == 0) continue;
    if (count < MAX_BATCH_LINES) {
      if (count > 0) batch += ",";
      batch += line;
      count++;
    } else {
      remainder += line + "\n";
    }
  }
  f.close();
  batch += "]}";

  if (count > 0 && postBatch(batch)) {
    if (remainder.length() == 0) {
      LittleFS.remove(QUEUE_PATH);
    } else {
      File out = LittleFS.open(QUEUE_PATH, FILE_WRITE);
      if (out) {
        out.print(remainder);
        out.close();
      }
    }
  }
}

void setup() {
  Serial.begin(115200);
  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  LittleFS.begin(true);
  prefs.begin("remotion", false);
  seqCounter = prefs.getUInt("seq", 0);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTime(0, 0, "pool.ntp.org");
}

void loop() {
  unsigned long now = millis();
  if (now - lastSampleMs < SAMPLE_INTERVAL_MS) {
    delay(20);
    return;
  }
  lastSampleMs = now;

  BandSample sample = readSensorsStub();
  uint32_t seq = nextSeq();

  if (WiFi.status() == WL_CONNECTED) {
    flushQueueIfConnected();
    String pkt = buildPacketJson(sample, seq, false);
    String body = "{\"packets\":[" + pkt + "]}";
    if (!postBatch(body)) {
      appendQueue(buildPacketJson(sample, seq, true));
    }
  } else {
    appendQueue(buildPacketJson(sample, seq, true));
  }
}
