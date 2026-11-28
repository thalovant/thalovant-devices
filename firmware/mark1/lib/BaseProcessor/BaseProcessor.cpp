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
#include "BaseProcessor.h"

BaseProcessor::BaseProcessor(const char *cmdName) : cmdStr(cmdName) {
	cmdStr += '.';
}

bool BaseProcessor::tryProcess(String& cmd) {
	if (cmd.startsWith(cmdStr)) {
		// change "abc.def" to just "def"
		cmd.remove(0, cmdStr.length());
		process(cmd);
		return true;
	}
	return false;
}
