// Tank process with on/off pump control and hysteresis.
// Call it from a cyclic task with a 100 ms interval (or change rDt to match).
// This is the same model as the Python simulator (src/plc_bridge/simulator.py).
PROGRAM PRG_TankSim
VAR CONSTANT
    rDt          : REAL := 0.1;     // s, must equal the task cycle time
    rLevelLow    : REAL := 20.0;    // %, pump on
    rLevelHigh   : REAL := 80.0;    // %, pump off
    rRatedSpeed  : REAL := 1450.0;  // rpm
END_VAR
VAR
    rT           : REAL;
    rTargetSpeed : REAL;
    rOutflow     : REAL;
    rTargetTemp  : REAL;
END_VAR

rT := rT + rDt;
GVL_Bridge.udiCycleCount := GVL_Bridge.udiCycleCount + 1;

// Two-point control
IF GVL_Bridge.rTankLevel <= rLevelLow THEN
    GVL_Bridge.bPumpRunning := TRUE;
ELSIF GVL_Bridge.rTankLevel >= rLevelHigh THEN
    GVL_Bridge.bPumpRunning := FALSE;
END_IF

// Motor ramps towards its target speed
rTargetSpeed := SEL(GVL_Bridge.bPumpRunning, 0.0, rRatedSpeed);
GVL_Bridge.stMotor.rSpeed := GVL_Bridge.stMotor.rSpeed
    + (rTargetSpeed - GVL_Bridge.stMotor.rSpeed) * MIN(1.0, rDt * 2.0);
GVL_Bridge.stMotor.rCurrent := 0.4 + 7.5 * GVL_Bridge.stMotor.rSpeed / rRatedSpeed;

// Mass balance with a slowly varying consumer
GVL_Bridge.rFlowIn := 120.0 * GVL_Bridge.stMotor.rSpeed / rRatedSpeed;
rOutflow := 60.0 + 20.0 * SIN(rT / 15.0);
GVL_Bridge.rTankLevel := LIMIT(0.0,
    GVL_Bridge.rTankLevel + (GVL_Bridge.rFlowIn - rOutflow) / 60.0 * rDt * 2.0,
    100.0);

// The liquid warms up while the pump runs
rTargetTemp := 22.0 + 6.0 * GVL_Bridge.stMotor.rSpeed / rRatedSpeed;
GVL_Bridge.rTankTemp := GVL_Bridge.rTankTemp + (rTargetTemp - GVL_Bridge.rTankTemp) * rDt * 0.05;

GVL_Bridge.bHighLevelAlarm := GVL_Bridge.rTankLevel >= 95.0;

IF GVL_Bridge.bHighLevelAlarm THEN
    GVL_Bridge.sState := 'ALARM_HIGH';
ELSIF GVL_Bridge.bPumpRunning THEN
    GVL_Bridge.sState := 'FILLING';
ELSE
    GVL_Bridge.sState := 'DRAINING';
END_IF
