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
#include "MouthProcessor.h"
#include "MycroftMouth.h"

MouthProcessor::MouthProcessor()
  : BaseProcessor("mouth")
{
}

void MouthProcessor::process(String& cmd) {
	MycroftMouth&	mouth = MycroftMouth::instance();

	if (cmd.startsWith("lips=")) {
		int comma = cmd.indexOf(',');
		if (comma > 5)
			mouth.lips(atol(cmd.c_str() + 5), atol(cmd.c_str() + comma + 1));
	} else if (cmd.startsWith("speed=")) {
		mouth.setSpeed(atol(cmd.c_str() + 6));
	} else if (cmd.startsWith("level=")) {
		mouth.setLevel(cmd.substring(6).toInt());
	} else if (cmd.startsWith("reset")) {
		mouth.reset();
	} else if (cmd.startsWith("faketalk")) {
		mouth.fakeTalk();
	} else if (cmd.startsWith("talk")) {
		mouth.talk();
	} else if (cmd.startsWith("listen")) {
		mouth.listen();
	} else if (cmd.startsWith("think")) {
		mouth.think();
	} else if (cmd.startsWith("text=")) {
		cmd.remove(0, 5);		// "text="
		mouth.write(cmd);		// takes the buffer
	} else if (cmd.startsWith("icon")) {
		// +5 to skip "icon="
		mouth.showIcon(cmd.length() > 5 ? cmd.c_str() + 5 : "");
	} else if (cmd.startsWith("viseme=")) {
		// substring(5) to skip "viseme="
		mouth.viseme(cmd.substring(7));
	}

}
