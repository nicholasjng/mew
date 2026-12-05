// The parts of the _core module, each bound in its own file.

#pragma once

#include <nanobind/nanobind.h>

namespace mew {

void register_managers(nanobind::module_& m);
void register_registry(nanobind::module_& m);
void register_reporter(nanobind::module_& m);
void register_state(nanobind::module_& m);

}  // namespace mew
