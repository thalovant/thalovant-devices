// Modified by Thalovant, 2026. The changes are listed in firmware/mark1/README.md.
/**                                                                         
#Copyright 2017, Mycroft AI, Inc.
#
#Licensed under the Apache License, Version 2.0 (the "License");
#you may not use this file except in compliance with the License.
#You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
#Unless required by applicable law or agreed to in writing, software
#distributed under the License is distributed on an "AS IS" BASIS,
#WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#See the License for the specific language governing permissions and
#limitations under the License.
**/
#pragma once

#include <Arduino.h>

class BaseProcessor {
public:
	// Returns true if successfully processed command. The namespace is taken off `cmd` itself: the chip has no
	// memory to spare for a second copy of a line.
	bool tryProcess(String& cmd);

protected:
	BaseProcessor(const char *cmdName);
	virtual void process(String& cmd) = 0;

private:
	String cmdStr;
};
