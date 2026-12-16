#pragma once

#include "esphome/core/defines.h"

#ifdef USE_LIBRETINY

#include <cstdint>
#include <memory>
#include <string>

#include "esphome/core/component.h"
#ifdef USE_OTA_STATE_LISTENER
#include "esphome/components/ota/ota_backend.h"
#endif
#include "lamp_core.h"

namespace esphome {
namespace librevee_lamp {

/// Boot guard (docs/devices/esphome-lamps.md, "Boot guard"). Counts boots that were not confirmed
/// healthy; after `max_failed_boots` in a row it clears one bit of this slot's own image header so the
/// boot stage starts the fallback firmware in the other slot, then resets. The decision logic is
/// core::BootGuard (lamp_core.h, host-tested); this class only supplies flash access, the boot table and
/// the timing. It runs before every other component and writes only inside the running slot. It is
/// off unless `boot_guard:` is in the YAML, and does nothing on a board whose map it cannot verify.
/// When `preserve_fallback_on_ota` is enabled on a serial-selecting AmebaZ2 bootloader, it re-validates
/// the previous working slot after an ESPHome OTA completes (only when the new image has a strictly higher
/// serial), giving A/B automatic rollback across every future ESPHome update.
class BootGuardComponent : public Component
#ifdef USE_OTA_STATE_LISTENER
                           ,
                           public ota::OTAGlobalStateListener
#endif
{
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  /// Earlier than every platform component: the guard has to run before anything that can crash.
  float get_setup_priority() const override { return setup_priority::POWER + 100.0f; }

  void set_profile(const core::Profile *p) { this->profile_ = p; }
  void set_max_failed(uint8_t v) { this->max_failed_ = v; }
  void set_confirm_after_ms(uint32_t v) { this->confirm_after_ms_ = v; }
  void set_require_wifi(bool v) { this->require_wifi_ = v; }
  void set_preserve_fallback_on_ota(bool v) { this->preserve_fallback_on_ota_ = v; }
  /// Called by LibreveeLamp::setup() (skipped during ESPHome safe mode) so safe mode never confirms a boot.
  void set_normal_boot() { this->normal_boot_ = true; }
  /// Explicit owner-triggered rollback to the untouched fallback slot (clears only this slot's +0xE8 byte).
  bool rollback_to_stock();

#ifdef USE_OTA_STATE_LISTENER
  void on_ota_global_state(ota::OTAState state, float progress, uint8_t error, ota::OTAComponent *component) override;
#endif

  /// Copies the status line out once per change.
  bool take_status(std::string &out) {
    if (!this->status_dirty_)
      return false;
    this->status_dirty_ = false;
    out = this->status_;
    return true;
  }
  const std::string &status() const { return this->status_; }

 protected:
  void set_status_(const char *text);
  void preserve_fallback_after_ota_();

  const core::Profile *profile_{nullptr};
  uint8_t max_failed_{12};
  uint32_t confirm_after_ms_{120000};
  bool require_wifi_{false};
  bool preserve_fallback_on_ota_{true};
  bool normal_boot_{false};
  std::unique_ptr<core::FlashIo> flash_;
  std::unique_ptr<core::BootGuard> guard_;
  uint32_t confirm_at_ms_{0};
  std::string status_{"not run"};
  bool status_dirty_{true};
};

}  // namespace librevee_lamp
}  // namespace esphome

#endif  // USE_LIBRETINY
