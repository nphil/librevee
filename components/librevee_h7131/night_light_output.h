#pragma once

#include "esphome/core/defines.h"

#ifdef USE_LIBREVEE_H7131_NIGHT_LIGHT

#include "esphome/components/light/light_output.h"
#include "esphome/components/light/light_state.h"
#include "esphome/components/output/float_output.h"

#include "night_light_core.h"

namespace esphome {
namespace librevee_h7131 {

class LibreveeH7131NightLight : public light::LightOutput {
 public:
  void set_red(output::FloatOutput *output) { this->red_ = output; }
  void set_green(output::FloatOutput *output) { this->green_ = output; }
  void set_blue(output::FloatOutput *output) { this->blue_ = output; }

  light::LightTraits get_traits() override {
    auto traits = light::LightTraits();
    traits.set_supported_color_modes({light::ColorMode::RGB});
    return traits;
  }

  void write_state(light::LightState *state) override {
    const auto &v = state->current_values;
    const NightLightDuty duty = night_light_duty(v.get_state() * v.get_brightness(), v.get_color_brightness(),
                                                 v.get_red(), v.get_green(), v.get_blue());
    this->red_->set_level(duty.r);
    this->green_->set_level(duty.g);
    this->blue_->set_level(duty.b);
  }

 protected:
  output::FloatOutput *red_{nullptr};
  output::FloatOutput *green_{nullptr};
  output::FloatOutput *blue_{nullptr};
};

}  // namespace librevee_h7131
}  // namespace esphome

#endif  // USE_LIBREVEE_H7131_NIGHT_LIGHT
