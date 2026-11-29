-- ER Echo companion logic 96720. The DLL sets these transient bits before
-- waking the active goal. String-indexed numbers belong to each AI instance.
local function order(ai)
    if ai:GetTeamType(TARGET_SELF) ~= 47 then return 0 end
    if ai:IsEventFlag(6734) then return 2 end
    if ai:IsEventFlag(6733) then
        if ai:IsEventFlag(6735) then return 3 end
        return 1
    end
    return 0
end

function erEcho96720_Logic(ai)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15502)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15452)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15514)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15515)
    local mode = order(ai)
    local gesture = ai:GetStringIndexedNumber("EchoGestureInput")
    if gesture ~= 0 then
        ai:SetStringIndexedNumber("EchoGestureInput", 0)
        if not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping() then
            if gesture == -1 then
                ai:SetStringIndexedNumber("EchoGestureHolding", 0)
                -- A short movement input asks HKS to play the gesture's own ending.
                ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.25, NPC_ATK_Up, TARGET_NONE)
                if mode == 0 then return end
            elseif mode == 0 and not ai:IsBattleState() and ai:HasSpecialEffectId(TARGET_SELF, 14010) then
                -- Same NPC action as the game's event request 80 in common10000.
                ai:SetStringIndexedNumber("EchoGestureHolding", 1)
                ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.3, 1000 + gesture - 1, TARGET_NONE)
                return
            end
        end
    end
    if ai:GetStringIndexedNumber("EchoGestureHolding") == 1 then
        if mode == 0 and ai:HasSpecialEffectId(TARGET_SELF, 14010) then
            -- Let HKS keep the pose. An ordinary follow or combat replan can
            -- otherwise send movement input and make this actor stand early.
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_SELF)
            return
        end
        ai:SetStringIndexedNumber("EchoGestureHolding", 0)
    end
    local changed = ai:GetStringIndexedNumber("EchoOrder") ~= mode
    ai:SetStringIndexedNumber("EchoOrder", mode)
    if mode == 0 then
        common10000_Logic(ai)
        return
    end

    if changed then ai:SetEventFlag(6736, true) end
    if mode ~= 2 and changed then
        ai:SetStringIndexedNumber("EchoEngaged", 0)
        -- This point stays fixed when the host subsequently turns or walks.
        local reach = ai:GetExistMeshOnLineDistSpecifyAngle(TARGET_HOSTPLAYER, 0, 30, AI_SPA_DIR_TYPE_TargetF)
        reach = math.max(0, math.min(reach, 30))
        ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_HOSTPLAYER, 0, reach, AI_SPA_DIR_TYPE_TargetF)
        ai:SetStringIndexedNumber("EchoReach", reach)
    end
    if ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping() then
        COMMON_EasySetup_Initial(ai)
        return
    end
    if mode == 2 then
        if ai:GetStringIndexedNumber("EchoWarp") == 1 then
            ai:SetStringIndexedNumber("EchoWarp", 0)
            if ai:GetDist(TARGET_HOSTPLAYER) > 3 and not ai:IsLadderAct(TARGET_HOSTPLAYER) then
                ai:SetEventFlag(6738, true)
                ai:AddTopGoal(GOAL_COMMON_ToTargetWarp, 2, TARGET_HOSTPLAYER, AI_DIR_TYPE_B, 1.5, TARGET_HOSTPLAYER)
                return
            end
        end
        if ai:GetDist(TARGET_HOSTPLAYER) > 2 then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 2, TARGET_HOSTPLAYER, 2, TARGET_SELF, false, -1)
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_HOSTPLAYER)
        end
    elseif ai:IsSearchTarget(TARGET_ENE_0)
        and ai:GetDistAtoB(TARGET_ENE_0, POINT_AI_FIXED_POS) <= ai:GetStringIndexedNumber("EchoReach") then
        if ai:GetStringIndexedNumber("EchoEngaged") == 0 then
            if ai:GetDist(TARGET_ENE_0) > 2 then
                ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 1.5, TARGET_ENE_0, false, -1)
            else
                ai:SetStringIndexedNumber("EchoEngaged", 1)
                ai:SetEventFlag(6737, true)
                ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 2, NPC_ATK_R1, TARGET_ENE_0, 999, 0, 0)
            end
        elseif ai:IsBattleState() or ai:GetDist(TARGET_ENE_0) <= 3 then
            ai:SetEventFlag(6737, true)
            ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
        else
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 2, TARGET_ENE_0, false, -1)
        end
    elseif ai:GetDist(POINT_AI_FIXED_POS) > 2 then
        ai:SetStringIndexedNumber("EchoEngaged", 0)
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, POINT_AI_FIXED_POS, 1.5, TARGET_SELF, false, -1)
    else
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_SELF)
    end
end

function erEcho96720_Interupt(ai, goal)
    local mode = order(ai)
    local activation = ai:IsInterupt(INTERUPT_ActivateSpecialEffect)
    local warp = mode == 2 and activation and ai:GetSpecialEffectActivateInterruptId(15452)
    local gesture = 0
    if activation and ai:GetTeamType(TARGET_SELF) == 47 then
        if ai:GetSpecialEffectActivateInterruptId(15514) and ai:IsEventFlag(6750) then
            gesture = -1
        elseif mode == 0 and ai:GetSpecialEffectActivateInterruptId(15515)
            and not ai:IsBattleState() and not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping() then
            -- Only the signaled actor reads the DLL's gesture number.
            for i = 0, 9 do
                if ai:IsEventFlag(6740 + i) then gesture = gesture + 2 ^ i end
            end
        end
    end
    if warp or gesture ~= 0 or mode ~= ai:GetStringIndexedNumber("EchoOrder") then
        if gesture ~= 0 then ai:SetStringIndexedNumber("EchoGestureInput", gesture) end
        if warp then ai:SetStringIndexedNumber("EchoWarp", 1)
        else ai:SetStringIndexedNumber("EchoWarp", 0) end
        goal:ClearSubGoal()
        ai:Replaning()
        return true
    end
    return false
end
