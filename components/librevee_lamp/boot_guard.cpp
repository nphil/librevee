#include "boot_guard.h"

#ifdef USE_LIBRETINY

#include <libretiny.h>

#include "esphome/components/network/util.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

// The guard needs the AmebaZ2 boot table and the two slot offsets the build was configured with.
#if LT_RTL8720C && defined(FLASH_OTA1_OFFSET) && defined(FLASH_OTA2_OFFSET) && defined(FLASH_OTA1_LENGTH) && \
    defined(FLASH_OTA2_LENGTH)
#include <sdk_private.h>
#define LIBREVEE_BOOT_GUARD_SUPPORTED 1
static_assert(FLASH_OTA1_LENGTH == FLASH_OTA2_LENGTH, "boot guard: the two OTA slots must be the same size");
// LibreTiny realtek-ambz2 internal OTA helpers (lt_ota.c):
extern "C" {
bool lt_ota_image_revalidate(uint32_t index);
}
#endif

namespace esphome {
namespace librevee_lamp {

static const char *const TAG = "librevee_lamp.boot_guard";

#ifdef LIBREVEE_BOOT_GUARD_SUPPORTED
namespace {

/// LibreTiny flash access. lt_flash_write programs without erasing (it can only clear bits), exactly
/// what the guard's rules need.
class LtFlash : public core::FlashIo {
 public:
  bool read(uint32_t offset, uint8_t *buf, size_t len) override { return lt_flash_read(offset, buf, len) == len; }
  bool program(uint32_t offset, const uint8_t *data, size_t len) override {
    return lt_flash_write(offset, data, len) == len;
  }
  bool erase_sector(uint32_t offset) override { return lt_flash_erase_block(offset); }
};

}  // namespace
#endif

void BootGuardComponent::set_status_(const char *text) {
  if (this->status_ != text) {
    this->status_ = text;
    this->status_dirty_ = true;
  }
}

void BootGuardComponent::setup() {
#ifdef LIBREVEE_BOOT_GUARD_SUPPORTED
  if (this->profile_ == nullptr) {
    this->set_status_("inactive: no lamp model");
    this->disable_loop();
    return;
  }
  const fw_img_export_info_type_t *table = hal_flash_boot_stubs.fw_img_info_tbl_query();
  if (table == nullptr) {
    this->set_status_("inactive: no boot table");
    this->disable_loop();
    return;
  }
  core::BootInfo info;
  info.start[1] = table->fw1_start_offset;
  info.start[2] = table->fw2_start_offset;
  info.valid[1] = table->fw1_valid != 0;
  info.valid[2] = table->fw2_valid != 0;
  info.loaded = table->loaded_fw_idx;

  core::GuardConfig cfg;
  cfg.max_failed = this->max_failed_;
  cfg.start[1] = FLASH_OTA1_OFFSET;
  cfg.start[2] = FLASH_OTA2_OFFSET;
  cfg.slot_len = FLASH_OTA1_LENGTH;
  cfg.window_end = this->profile_->flash_window_end;

  this->flash_ = std::make_unique<LtFlash>();
  this->guard_ = std::make_unique<core::BootGuard>(*this->flash_, cfg, info);
  core::GuardState state = this->guard_->run();

#ifdef USE_OTA_STATE_LISTENER
  if (this->preserve_fallback_on_ota_)
    ota::get_global_ota_callback()->add_global_state_listener(this);
#endif

  char text[96];
  this->guard_->describe(text, sizeof(text));
  this->set_status_(text);
  if (state == core::GuardState::ROLLED_BACK) {
    // The guard has cleared this slot's header bit. Reset now: the boot stage picks the other slot.
    ESP_LOGE(TAG, "%s; restarting into the other firmware", text);
    arch_restart();
  }
  if (state == core::GuardState::ARMED)
    this->confirm_at_ms_ = millis() + this->confirm_after_ms_;
  else
    this->disable_loop();
#else
  this->set_status_("inactive: this build has no AmebaZ2 boot table");
  this->disable_loop();
#endif
}

void BootGuardComponent::loop() {
#ifdef LIBREVEE_BOOT_GUARD_SUPPORTED
  if (this->guard_ == nullptr || this->guard_->state() != core::GuardState::ARMED)
    return;
  if (!this->normal_boot_)
    return;  // never confirm a safe-mode boot as healthy
  if (static_cast<int32_t>(millis() - this->confirm_at_ms_) < 0)
    return;
  if (this->require_wifi_ && !network::is_connected())
    return;
  if (this->guard_->confirm())
    ESP_LOGI(TAG, "Boot confirmed healthy; the unconfirmed-boot count is reset");
  else
    ESP_LOGW(TAG, "Could not record the boot confirmation");
  char text[96];
  this->guard_->describe(text, sizeof(text));
  this->set_status_(text);
  this->disable_loop();
#endif
}

bool BootGuardComponent::rollback_to_stock() {
#ifdef LIBREVEE_BOOT_GUARD_SUPPORTED
  if (this->guard_ == nullptr) {
    ESP_LOGW(TAG, "Rollback refused: boot guard did not initialize");
    return false;
  }
  if (!this->guard_->rollback_now()) {
    char text[96];
    this->guard_->describe(text, sizeof(text));
    this->set_status_(text);
    ESP_LOGW(TAG, "Rollback refused: %s", text);
    return false;
  }
  this->set_status_("rolling back to stock firmware");
  ESP_LOGW(TAG, "Cleared this slot's header byte; restarting into the fallback firmware");
  delay(100);
  arch_restart();
  return true;
#else
  ESP_LOGW(TAG, "Rollback refused: unsupported platform");
  return false;
#endif
}

#ifdef USE_OTA_STATE_LISTENER
void BootGuardComponent::on_ota_global_state(ota::OTAState state, float /*progress*/, uint8_t /*error*/,
                                             ota::OTAComponent * /*component*/) {
  if (state == ota::OTA_COMPLETED && this->preserve_fallback_on_ota_)
    this->preserve_fallback_after_ota_();
}
#endif

void BootGuardComponent::preserve_fallback_after_ota_() {
#ifdef LIBREVEE_BOOT_GUARD_SUPPORTED
  if (this->profile_ == nullptr || this->flash_ == nullptr)
    return;
  const fw_img_export_info_type_t *table = hal_flash_boot_stubs.fw_img_info_tbl_query();
  if (table == nullptr)
    return;

  // Verify the bootloader uses serial-number selection (same check as LibreTiny lt_ota.c:
  // bit-flag bootloaders contain the literal string "fw1 USE" in the bootloader flash region).
  // Default false so an unknown build without FLASH_BOOT_* never touches the old slot.
  bool is_serial_switch = false;
#if defined(FLASH_BOOT_OFFSET) && defined(FLASH_BOOT_LENGTH)
  is_serial_switch = true;
  for (uint32_t pos = 0; pos + 7 <= FLASH_BOOT_LENGTH; pos++) {
    if (memcmp(reinterpret_cast<const void *>(SPI_FLASH_BASE + FLASH_BOOT_OFFSET + pos), "fw1 USE", 7) == 0) {
      is_serial_switch = false;
      break;
    }
  }
#endif

  core::GuardConfig cfg;
  cfg.max_failed = this->max_failed_;
  cfg.start[1] = FLASH_OTA1_OFFSET;
  cfg.start[2] = FLASH_OTA2_OFFSET;
  cfg.slot_len = FLASH_OTA1_LENGTH;
  cfg.window_end = this->profile_->flash_window_end;

  // Enforce the same ROM boot-table geometry check as BootGuard::run(): never touch flash
  // if the compiled slot offsets disagree with the hardware boot table.
  if (table->fw1_start_offset != cfg.start[1] || table->fw2_start_offset != cfg.start[2]) {
    ESP_LOGW(TAG, "Skipping A/B fallback preservation after OTA (ROM boot-table geometry mismatch)");
    return;
  }

  uint8_t loaded = table->loaded_fw_idx;
  if (!core::BootGuard::should_preserve_fallback(*this->flash_, cfg, loaded, is_serial_switch)) {
    ESP_LOGW(TAG, "Skipping A/B fallback preservation after OTA (serial/layout/bootloader check did not pass)");
    return;
  }
  if (lt_ota_image_revalidate(loaded)) {
    ESP_LOGI(TAG, "Preserved slot %u as A/B rollback fallback for the incoming firmware",
             static_cast<unsigned>(loaded));
  } else {
    ESP_LOGW(TAG, "Failed to re-validate slot %u after OTA; new slot remains active", static_cast<unsigned>(loaded));
  }
#endif
}

void BootGuardComponent::dump_config() {
  ESP_LOGCONFIG(TAG,
                "Boot guard:\n"
                "  Status: %s\n"
                "  Rollback after: %u unconfirmed boots\n"
                "  Boot is confirmed after: %u s%s\n"
                "  Preserve A/B fallback across OTA: %s",
                this->status_.c_str(), static_cast<unsigned>(this->max_failed_),
                static_cast<unsigned>(this->confirm_after_ms_ / 1000), this->require_wifi_ ? " with Wi-Fi up" : "",
                YESNO(this->preserve_fallback_on_ota_));
}

}  // namespace librevee_lamp
}  // namespace esphome

#endif  // USE_LIBRETINY
