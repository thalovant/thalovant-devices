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
#include "WeatherProcessor.h"
#include "MycroftWeather.h"
#include "MycroftMouth.h"
#include "MycroftEyes.h"

WeatherProcessor::WeatherProcessor()
  : BaseProcessor("weather")
{
}

void WeatherProcessor::process(String& cmd) {
	if (cmd.startsWith("display=")) {
                // Format:   display=temp,image
                String  temp;
                byte    c = 8;
                while (c < cmd.length() && cmd[c] != ',') {
                        if (temp.length() < 4)        // a temperature has three characters at most
                                temp += cmd[c];
                        c++;
                }

                weather.display(temp, c + 1 < cmd.length() ? cmd.c_str() + c + 1 : "");
	}
}
